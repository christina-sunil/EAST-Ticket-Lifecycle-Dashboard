"""Standalone EAST ownership page. Add only this file under pages/.
Secrets: SN_USERNAME/SN_PASSWORD (preferred if configured), or SN_API_KEY.
"""
import io
import re
from datetime import datetime

import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="EAST Ticket Ownership", layout="wide")
st.title("EAST Ticket Ownership & Escalation Analysis")
st.caption("Business days exclude Saturdays and Sundays. Partial weekdays count as fractions of 24 hours. Queue ownership is not hands-on work time.")

BASE = "https://progress1.service-now.com"
# EXACT approved groups. The extra MuleSoft spelling is only an alias, not another group.
APPROVED = {
    "IT Supp: EAST - Delivery": "L1",
    "IT Supp: EAST - Leads": "L2",
    "IT Supp: System Access Requests": "Access",
    "IT Supp: System Admins": "L3",
    "IT Supp: ShareFile - CPQ": "L3",
    "IT Supp: Quote to Invoice": "L3",
    "IT Supp: Lead to Opp": "L3",
    "IT Supp: Mulesoft Product Support": "L3",
    "IT Supp: EA Shared Services": "L3",
    "IT Supp: CS/TS": "L3",
}
ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")

def text(v):
    return str(v.get("value") or "") if isinstance(v, dict) else str(v or "")

def timestamp(v):
    return pd.to_datetime(text(v), errors="coerce")

def normalize_name(name):
    name = text(name).strip()
    if name.casefold() == "it supp: mulesoft product support":
        return "IT Supp: Mulesoft Product Support"
    return name

def level_of(name):
    return APPROVED.get(normalize_name(name))

def fetch(table, query, fields, limit):
    headers = {"Accept": "application/json"}
    auth = None
    if st.secrets.get("SN_USERNAME", "") and st.secrets.get("SN_PASSWORD", ""):
        auth = (st.secrets["SN_USERNAME"], st.secrets["SN_PASSWORD"])
    elif st.secrets.get("SN_API_KEY", ""):
        headers["x-sn-apikey"] = st.secrets["SN_API_KEY"]
    else:
        raise RuntimeError("Configure ServiceNow authentication in Streamlit Secrets.")
    result = []
    for offset in range(0, limit, 200):
        size = min(200, limit - offset)
        response = requests.get(
            f"{BASE}/api/now/table/{table}", headers=headers, auth=auth,
            params={"sysparm_query": query, "sysparm_fields": fields,
                    "sysparm_display_value": "false", "sysparm_limit": size,
                    "sysparm_offset": offset}, timeout=45)
        response.raise_for_status()
        batch = response.json().get("result", [])
        result.extend(batch)
        if len(batch) < size:
            break
    return result

@st.cache_data(ttl=900, show_spinner=False)
def load_tickets(status, days, limit):
    # Only tickets currently assigned to one of the approved groups.
    group_query = "assignment_group.nameIN" + ",".join(APPROVED)
    if status == "Open":
        query = "active=true^" + group_query
    else:
        cutoff = (pd.Timestamp.now() - pd.Timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        query = "active=false^sys_updated_on>=" + cutoff + "^" + group_query
    return fetch("task", query + "^ORDERBYDESCsys_updated_on",
                 "sys_id,number,sys_created_on,closed_at,active,assignment_group", limit)

@st.cache_data(ttl=1800, show_spinner=False)
def load_audit(sys_id):
    return fetch("sys_audit", "documentkey=" + sys_id + "^fieldname=assignment_group^ORDERBYsys_created_on",
                 "sys_created_on,oldvalue,newvalue", 2000)

@st.cache_data(ttl=1800, show_spinner=False)
def resolve_group_ids(ids):
    mapping = {}
    ids = sorted(set(x for x in ids if ID_RE.fullmatch(x)))
    for pos in range(0, len(ids), 40):
        batch = ids[pos:pos+40]
        for row in fetch("sys_user_group", "sys_idIN" + ",".join(batch), "sys_id,name", len(batch)):
            if text(row.get("name")):
                mapping[text(row.get("sys_id"))] = normalize_name(row.get("name"))
    return mapping

def group_name(raw, names):
    raw = text(raw)
    if ID_RE.fullmatch(raw):
        return names.get(raw)  # None when not resolvable; never guess.
    return normalize_name(raw) if raw else None

def business_days(start, end):
    if pd.isna(start) or pd.isna(end) or end <= start:
        return 0.0
    day = start.normalize()
    hours = 0.0
    while day < end:
        following = day + pd.Timedelta(days=1)
        if day.weekday() < 5:
            hours += max(0.0, (min(end, following) - max(start, day)).total_seconds()) / 3600
        day = following
    return hours / 24

SUMMARY_COLS = ["Ticket", "Opened On", "L1 Received", "L1 Days",
                "L2 Received", "L2 Days", "L3 Received", "L3 Days",
                "Current Team", "Current Team Days", "Status", "History Quality"]

def analyze(ticket, audit_rows, names, now):
    number = text(ticket.get("number"))
    created = timestamp(ticket.get("sys_created_on"))
    active = text(ticket.get("active")).lower() == "true"
    end = now if active else timestamp(ticket.get("closed_at"))
    current = group_name(ticket.get("assignment_group"), names)
    row = {"Ticket": number, "Opened On": created,
           "L1 Received": pd.NaT, "L1 Days": None,
           "L2 Received": pd.NaT, "L2 Days": None,
           "L3 Received": pd.NaT, "L3 Days": None,
           "Current Team": current or "Unknown group", "Current Team Days": None,
           "Status": "Open" if active else "Closed", "History Quality": "Unverified"}
    if pd.isna(created) or pd.isna(end) or end < created:
        row["History Quality"] = "Missing creation/closure timestamp"
        return row, []
    if len(audit_rows) >= 2000:
        row["History Quality"] = "Audit row limit reached"
        return row, []
    events = []
    for event in audit_rows:
        at = timestamp(event.get("sys_created_on"))
        if pd.isna(at) or at < created or at > end:
            continue
        old = group_name(event.get("oldvalue"), names)
        new = group_name(event.get("newvalue"), names)
        events.append((at, old, new))
    events.sort(key=lambda x: x[0])
    if not events or events[0][1] is None:
        row["History Quality"] = "Initial assignment history missing"
        return row, []
    segments = []
    group = events[0][1]
    start = created
    consistent = True
    for at, old, new in events:
        if old != group or new is None:
            consistent = False
        segments.append((start, at, group))
        group, start = new, at
    segments.append((start, end, group))
    if group != current or current is None:
        consistent = False
    if not consistent:
        row["History Quality"] = "Unresolved group / audit continuity mismatch"
        return row, []
    totals = {"L1": 0.0, "L2": 0.0, "L3": 0.0}
    displayed = []
    for a, b, name in segments:
        lvl = level_of(name)
        if lvl not in ("L1", "L2", "L3", "Access"):
            continue  # Exclude ALL non-approved groups from report and exports.
        days = business_days(a, b)
        if lvl in totals:
            totals[lvl] += days
            row[lvl + " Received"] = a  # Latest entry if level visited repeatedly.
        displayed.append({"Ticket": number, "Received": a, "Transferred / End": b,
                          "Assignment Group": name, "Level": lvl,
                          "Business Days": round(days, 2)})
    for lvl in totals:
        row[lvl + " Days"] = round(totals[lvl], 2)
    # Only compute current queue age if it belongs to an approved group.
    if level_of(current):
        row["Current Team Days"] = round(business_days(segments[-1][0], end), 2)
    row["History Quality"] = "Reconstructed (review completeness)"
    return row, displayed

with st.sidebar:
    scope = st.selectbox("Ticket population", ["Open", "Closed"])
    days = st.selectbox("Closed tickets updated within last", [30, 90, 180, 365], index=1)
    limit = st.selectbox("Maximum tickets", [200, 500, 1000, 2000], index=1)
    if st.button("Refresh API cache"):
        st.cache_data.clear()
        st.rerun()
st.info("Only the 10 approved assignment groups appear in the report and transfer history. Other teams are excluded from displayed rows and L1/L2/L3 durations. The current-group filter and selected ticket limit mean this is not an all-time historical inventory.")
try:
    with st.spinner("Loading tickets and historical assignment groups..."):
        population = load_tickets(scope, days, limit)
        if not population:
            st.warning("No tickets returned for this scope.")
            st.stop()
        histories = {}
        ids = set()
        for ticket in population:
            sys_id = text(ticket.get("sys_id"))
            histories[sys_id] = load_audit(sys_id)
            ids.add(text(ticket.get("assignment_group")))
            for event in histories[sys_id]:
                ids.add(text(event.get("oldvalue")))
                ids.add(text(event.get("newvalue")))
        names = resolve_group_ids(tuple(sorted(ids)))
    rows, detail, errors = [], [], []
    now = pd.Timestamp.now()
    for ticket in population:
        try:
            row, segments = analyze(ticket, histories[text(ticket.get("sys_id"))], names, now)
            rows.append(row)
            detail.extend(segments)
        except Exception as exc:
            errors.append(f"{text(ticket.get('number'))}: {type(exc).__name__}: {exc}")
    summary = pd.DataFrame(rows, columns=SUMMARY_COLS)
    history = pd.DataFrame(detail, columns=["Ticket", "Received", "Transferred / End", "Assignment Group", "Level", "Business Days"])
    if summary.empty:
        st.error("No tickets could be analyzed. " + (errors[0] if errors else ""))
        st.stop()
    c1, c2, c3 = st.columns(3)
    c1.metric("Tickets loaded", len(population))
    c2.metric("Histories reconstructed", int(summary["History Quality"].str.startswith("Reconstructed").sum()))
    c3.metric("Approved group transfers", len(history))
    if len(population) >= limit:
        st.warning("Ticket limit reached. Increase the limit to include more tickets.")
    if errors:
        st.warning(f"{len(errors)} ticket(s) failed analysis. Example: {errors[0]}")
    query = st.text_input("Optional ticket number filter").strip().upper()
    visible = summary[summary["Ticket"].str.contains(query, regex=False)] if query else summary
    st.subheader("Simple ticket ownership report")
    st.dataframe(visible, use_container_width=True, hide_index=True)
    st.caption("Received shows the most recent entry at that level. Days total all visits to that level. Blank values mean unverified, not zero.")
    visible_history = history[history["Ticket"].isin(visible["Ticket"])]
    with st.expander("View approved-group transfer history"):
        st.dataframe(visible_history, use_container_width=True, hide_index=True)
    st.download_button("Download simple report CSV", visible.to_csv(index=False).encode("utf-8-sig"),
                       "EAST_Ownership_Simple.csv", "text/csv")
    st.download_button("Download approved transfers CSV", visible_history.to_csv(index=False).encode("utf-8-sig"),
                       "EAST_Approved_Transfers.csv", "text/csv")
    try:
        import openpyxl
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            visible.to_excel(writer, index=False, sheet_name="Ownership")
            visible_history.to_excel(writer, index=False, sheet_name="Approved Transfers")
        st.download_button("Download Excel", buffer.getvalue(), "EAST_Ownership.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except ImportError:
        st.caption("Excel download requires openpyxl in requirements.txt. CSV exports work without it.")
except Exception as exc:
    st.error(f"ServiceNow data load failed: {type(exc).__name__}: {exc}")
