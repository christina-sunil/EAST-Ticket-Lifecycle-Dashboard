"""EAST Ticket Ownership Analysis: independent Streamlit multipage app page.
Install under pages/; configure SN_API_KEY or SN_USERNAME/SN_PASSWORD in Streamlit secrets.
Initial bounded batch; history outside the selected window/current groups is not guaranteed complete.
"""
import io
import time
from datetime import datetime
import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="EAST Ticket Ownership Analysis", layout="wide")
st.title("EAST Ticket Ownership & Escalation Analysis")
st.caption("Weekdays only (Mon-Fri), 24 hours per weekday; public holidays and office shifts are not excluded. Ownership is not hands-on work time.")
BASE = "https://progress1.service-now.com"
GROUPS = {
    "IT Supp: EAST - Delivery": "L1", "IT Supp: EAST - Leads": "L2",
    "IT Supp: System Access Requests": "Access", "IT Supp: System Admins": "L3",
    "IT Supp: ShareFile - CPQ": "L3", "IT Supp: Quote to Invoice": "L3",
    "IT Supp: Lead to Opp": "L3", "IT Supp: Mulesoft Product Support": "L3",
    "IT Supp: EA Shared Services": "L3", "IT Supp: CS/TS": "L3",
}
FIELDS = "sys_id,number,sys_created_on,sys_updated_on,closed_at,active,assignment_group,assigned_to"

def txt(v):
    if isinstance(v, dict):
        return str(v.get("value") or "")
    return str(v or "")

def ts(v):
    return pd.to_datetime(txt(v), errors="coerce")

def request_rows(table, query, fields, limit):
    headers = {"Accept": "application/json"}
    auth = None
    key = st.secrets.get("SN_API_KEY", "")
    if key:
        headers["x-sn-apikey"] = key
    elif st.secrets.get("SN_USERNAME", "") and st.secrets.get("SN_PASSWORD", ""):
        auth = (st.secrets["SN_USERNAME"], st.secrets["SN_PASSWORD"])
    else:
        raise RuntimeError("Set SN_API_KEY or SN_USERNAME/SN_PASSWORD in Streamlit Secrets.")
    results = []
    for offset in range(0, limit, 200):
        page_size = min(200, limit - offset)
        r = requests.get(f"{BASE}/api/now/table/{table}", headers=headers, auth=auth,
                         params={"sysparm_query": query, "sysparm_fields": fields,
                                 "sysparm_limit": page_size, "sysparm_offset": offset,
                                 "sysparm_display_value": "false"}, timeout=45)
        r.raise_for_status()
        batch = r.json().get("result", [])
        results.extend(batch)
        if len(batch) < page_size:
            break
    return results

@st.cache_data(ttl=1800, show_spinner=False)
def group_map():
    rows = request_rows("sys_user_group", "nameIN" + ",".join(GROUPS), "sys_id,name", 200)
    return {txt(r.get("sys_id")): txt(r.get("name")) for r in rows}

@st.cache_data(ttl=900, show_spinner=False)
def load_tickets(days, cap):
    cutoff = (pd.Timestamp.now() - pd.Timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    # Captures recently updated records in the configured support groups.
    # It is NOT an exhaustive historical population after transfers outside these groups.
    q = "sys_updated_on>=" + cutoff + "^assignment_group.nameIN" + ",".join(GROUPS) + "^ORDERBYDESCsys_updated_on"
    return request_rows("task", q, FIELDS, cap)

@st.cache_data(ttl=1800, show_spinner=False)
def load_audit(sys_id):
    return request_rows("sys_audit", "documentkey=" + sys_id + "^fieldname=assignment_group^ORDERBYsys_created_on",
                        "oldvalue,newvalue,sys_created_on", 2000)

def hours_weekdays(a, b):
    if pd.isna(a) or pd.isna(b) or b <= a:
        return 0.0
    day = a.normalize()
    total = 0.0
    while day < b:
        nxt = day + pd.Timedelta(days=1)
        if day.weekday() < 5:
            total += max(0, (min(b, nxt) - max(a, day)).total_seconds()) / 3600
        day = nxt
    return total

def build(ticket, names, now):
    num, sysid = txt(ticket.get("number")), txt(ticket.get("sys_id"))
    created = ts(ticket.get("sys_created_on"))
    active = txt(ticket.get("active")).lower() == "true"
    closed = ts(ticket.get("closed_at"))
    end = now if active else closed
    current_group = names.get(txt(ticket.get("assignment_group")), txt(ticket.get("assignment_group")))
    base = {"Ticket": num, "Status": "Open" if active else "Closed", "Created": created,
            "Current Group": current_group, "Current Level": GROUPS.get(current_group, "Other"),
            "L1 Days": None, "L2 Days": None, "L3 Days": None, "Access Days": None,
            "Current Queue Days": None, "Total Age Days": None, "L1 to L2": 0, "L2 to L3": 0,
            "History Quality": "Unverified"}
    if pd.isna(created) or pd.isna(end) or end < created:
        base["History Quality"] = "Missing creation/closure timestamp"
        return base, []
    base["Total Age Days"] = round(hours_weekdays(created, end) / 24, 2)
    audits = load_audit(sysid)
    if len(audits) >= 2000:
        base["History Quality"] = "Audit limit reached"
        return base, []
    events = []
    for a in audits:
        at = ts(a.get("sys_created_on"))
        if pd.isna(at) or at < created or at > end:
            continue
        old = names.get(txt(a.get("oldvalue")), txt(a.get("oldvalue")))
        new = names.get(txt(a.get("newvalue")), txt(a.get("newvalue")))
        events.append((at, old, new))
    events.sort(key=lambda x: x[0])
    if not events or not events[0][1]:
        base["History Quality"] = "Missing initial assignment history"
        return base, []
    group = events[0][1]
    start = created
    segments = []
    consistent = True
    for at, old, new in events:
        if not new or (old and old != group):
            consistent = False
        segments.append((start, at, group))
        if GROUPS.get(group) == "L1" and GROUPS.get(new) == "L2":
            base["L1 to L2"] += 1
        if GROUPS.get(group) == "L2" and GROUPS.get(new) == "L3":
            base["L2 to L3"] += 1
        group, start = new, at
    segments.append((start, end, group))
    if group != current_group:
        consistent = False
    if not consistent:
        base["History Quality"] = "Audit continuity mismatch"
        return base, []
    totals = {"L1": 0.0, "L2": 0.0, "L3": 0.0, "Access": 0.0}
    details = []
    for a, b, g in segments:
        level = GROUPS.get(g, "Other")
        h = hours_weekdays(a, b)
        if level in totals:
            totals[level] += h
        details.append({"Ticket": num, "From": a, "To": b, "Group": g,
                        "Level": level, "Weekday Hours": round(h, 2), "Weekday Days": round(h/24, 2)})
    for level in totals:
        base[level + " Days"] = round(totals[level]/24, 2)
    base["Current Queue Days"] = round(hours_weekdays(segments[-1][0], end)/24, 2)
    base["History Quality"] = "Reconstructed (review audit completeness)"
    return base, details

with st.sidebar:
    st.header("Data scope")
    days = st.selectbox("Updated within last", [7, 30, 90, 180, 365], index=2, format_func=lambda x: f"{x} days")
    cap = st.selectbox("Maximum tickets to retrieve", [50, 100, 200, 500], index=2)
    st.caption("Bounded recent sample. Records transferred outside the configured groups or not updated in this window may be absent.")
    if st.button("Refresh API cache"):
        st.cache_data.clear()
        st.rerun()

st.info("Initial bulk version: automatically analyzes up to the selected ticket limit. It is not yet an exhaustive all-time report; full historical coverage requires a broader task/audit extraction strategy.")
try:
    with st.spinner("Loading ServiceNow tickets..."):
        tickets = load_tickets(days, cap)
        names = group_map()
    if not tickets:
        st.warning("No tickets returned. Check API permissions and the selected scope.")
        st.stop()
    progress = st.progress(0, text="Reading assignment histories")
    records, detail_rows, errors = [], [], []
    now = pd.Timestamp.now()
    for i, t in enumerate(tickets):
        try:
            summary, detail = build(t, names, now)
            records.append(summary)
            detail_rows.extend(detail)
        except Exception as e:
            errors.append(f"{txt(t.get('number'))}: {type(e).__name__}: {e}")
        progress.progress((i+1)/len(tickets), text=f"Analyzed {i+1} of {len(tickets)}")
    progress.empty()
    df = pd.DataFrame(records)
    if df.empty:
        st.error("No tickets could be analyzed. Check task and sys_audit API access.")
        if errors:
            st.error(errors[0])
        st.stop()
    quality_ok = df["History Quality"].str.startswith("Reconstructed")
    a, b, c, d = st.columns(4)
    a.metric("Tickets loaded", len(tickets))
    b.metric("History reconstructed", int(quality_ok.sum()))
    c.metric("L1 to L2 movements", int(df.loc[quality_ok, "L1 to L2"].sum()))
    d.metric("L2 to L3 movements", int(df.loc[quality_ok, "L2 to L3"].sum()))
    if errors:
        st.warning(f"{len(errors)} ticket(s) failed API/history retrieval. Example: {errors[0]}")
    st.caption("Movement counts include repeated transfers, not necessarily unique tickets. Only reconstructed histories contribute to movement totals.")
    x, y, z = st.columns(3)
    with x:
        status = st.selectbox("Status", ["All", "Open", "Closed"])
    with y:
        level = st.selectbox("Current level", ["All", "L1", "L2", "L3", "Access", "Other"])
    with z:
        search = st.text_input("Filter ticket number", "").strip().upper()
    filtered = df.copy()
    if status != "All":
        filtered = filtered[filtered["Status"] == status]
    if level != "All":
        filtered = filtered[filtered["Current Level"] == level]
    if search:
        filtered = filtered[filtered["Ticket"].str.contains(search, regex=False)]
    st.subheader("Ticket ownership overview")
    st.dataframe(filtered, use_container_width=True, hide_index=True)
    st.caption("Blank ownership values mean the audit history could not be reconstructed reliably. Do not interpret them as zero.")
    st.subheader("Assignment timeline")
    details_df = pd.DataFrame(detail_rows)
    if not details_df.empty:
        st.dataframe(details_df[details_df["Ticket"].isin(filtered["Ticket"])], use_container_width=True, hide_index=True)
    def excel_bytes(summary, detail):
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            summary.to_excel(writer, index=False, sheet_name="Ownership summary")
            (detail if not detail.empty else pd.DataFrame({"Note": ["No verified timeline segments"]})).to_excel(writer, index=False, sheet_name="Timeline")
        return buf.getvalue()
    st.download_button("Download Excel report", excel_bytes(filtered, details_df[details_df["Ticket"].isin(filtered["Ticket"])] if not details_df.empty else details_df),
                       file_name="EAST_Ticket_Ownership_Analysis.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
except requests.HTTPError as e:
    st.error(f"ServiceNow API error: {e}. Verify access to task, sys_audit, and sys_user_group.")
except Exception as e:
    st.error(f"Unable to load ownership dashboard: {type(e).__name__}: {e}")
