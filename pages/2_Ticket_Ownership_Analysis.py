"""Standalone Streamlit page. Put inside your repository's pages/ folder.
Requires Streamlit secrets: SN_API_KEY (or SN_USERNAME and SN_PASSWORD).
"""
import datetime as dt
import requests
import streamlit as st
import pandas as pd

st.set_page_config(page_title="Ticket Ownership Analysis", layout="wide")
st.title("EAST Ticket Ownership & Escalation Analysis")
st.caption("Independent page. Existing dashboard calculations are unchanged. Weekends excluded; weekday hours are 24-hour periods, not office shifts.")
INSTANCE = "https://progress1.service-now.com"
GROUP_LEVELS = {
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

def api_get(table, query, fields, limit=500):
    headers = {"Accept": "application/json"}
    auth = None
    if st.secrets.get("SN_API_KEY", ""):
        headers["x-sn-apikey"] = st.secrets["SN_API_KEY"]
    elif st.secrets.get("SN_USERNAME", "") and st.secrets.get("SN_PASSWORD", ""):
        auth = (st.secrets["SN_USERNAME"], st.secrets["SN_PASSWORD"])
    else:
        raise ValueError("Configure SN_API_KEY or SN_USERNAME/SN_PASSWORD in Streamlit secrets.")
    out = []
    for offset in range(0, limit, 200):
        params = {"sysparm_query": query, "sysparm_fields": fields,
                  "sysparm_limit": min(200, limit-offset), "sysparm_offset": offset,
                  "sysparm_display_value": "false"}
        r = requests.get(f"{INSTANCE}/api/now/table/{table}", params=params,
                         headers=headers, auth=auth, timeout=40)
        r.raise_for_status()
        batch = r.json().get("result", [])
        out.extend(batch)
        if len(batch) < min(200, limit-offset):
            break
    return out

def value(x):
    return str(x.get("value", "") if isinstance(x, dict) else (x or ""))

def stamp(x):
    return pd.to_datetime(value(x), errors="coerce")

def weekday_hours(start, end):
    if pd.isna(start) or pd.isna(end) or end <= start:
        return 0.0
    cursor = start.normalize()
    total = 0.0
    while cursor < end:
        following = cursor + pd.Timedelta(days=1)
        if cursor.weekday() < 5:
            a, b = max(start, cursor), min(end, following)
            if b > a:
                total += (b-a).total_seconds()/3600
        cursor = following
    return total

@st.cache_data(ttl=1800, show_spinner=False)
def group_names():
    rows = api_get("sys_user_group", "nameIN" + ",".join(GROUP_LEVELS), "sys_id,name", 200)
    return {value(r.get("sys_id")): value(r.get("name")) for r in rows}

def resolve_group(raw, names):
    return names.get(value(raw), value(raw))

number = st.text_input("Ticket number (INC or RITM)", placeholder="RITM0264671").strip().upper()
if st.button("Analyze ticket", type="primary"):
    if not number.startswith(("INC", "RITM")) or not number[3:].isdigit():
        st.error("Enter a valid INC or RITM number.")
    else:
        try:
            with st.spinner("Reading ticket and audited assignment history..."):
                task = api_get("task", "number=" + number,
                               "sys_id,number,sys_created_on,opened_at,closed_at,active,assignment_group,assigned_to,state", 2)
                if len(task) != 1:
                    st.error("Ticket not found or not uniquely returned by the task API.")
                    st.stop()
                t = task[0]
                key = value(t.get("sys_id"))
                audits = api_get("sys_audit", "documentkey=" + key + "^fieldname=assignment_group^ORDERBYsys_created_on",
                                 "fieldname,oldvalue,newvalue,sys_created_on", 2000)
                names = group_names()
            created = stamp(t.get("sys_created_on"))
            if pd.isna(created):
                st.error("Ticket creation timestamp unavailable.")
                st.stop()
            active = value(t.get("active")).lower() == "true"
            closed = stamp(t.get("closed_at"))
            if not active and pd.isna(closed):
                st.warning("Closed ticket has no closed_at timestamp. Ownership end time cannot be established reliably.")
                st.stop()
            end = pd.Timestamp.now() if active else closed
            events = sorted([(stamp(a.get("sys_created_on")), resolve_group(a.get("oldvalue"), names),
                              resolve_group(a.get("newvalue"), names)) for a in audits], key=lambda x:x[0])
            events = [e for e in events if not pd.isna(e[0]) and created <= e[0] <= end]
            if not audits:
                st.warning("No assignment-group audit history returned. Cannot reconstruct historical ownership reliably.")
                st.stop()
            initial = events[0][1]
            if not initial:
                st.warning("First audited change has no previous group. Earlier ownership is unknown.")
            current = initial
            since = created
            segments = []
            for when, old, new in events:
                if when < since or not new:
                    continue
                segments.append({"From": since, "To": when, "Assignment group": current,
                                 "Level": GROUP_LEVELS.get(current, "Other/Unknown"),
                                 "Weekday hours": round(weekday_hours(since, when), 2)})
                since, current = when, new
            final_group = resolve_group(t.get("assignment_group"), names)
            if final_group != current:
                st.warning("Current group differs from final audit event. History may be incomplete; review before using totals.")
            segments.append({"From": since, "To": end, "Assignment group": current,
                             "Level": GROUP_LEVELS.get(current, "Other/Unknown"),
                             "Weekday hours": round(weekday_hours(since, end), 2)})
            df = pd.DataFrame(segments)
            st.subheader(number + " | Ownership timeline")
            st.write("Created:", created, "| Status:", "Open" if active else "Closed", "| End:", end)
            st.dataframe(df, use_container_width=True, hide_index=True)
            totals = df.groupby("Level", as_index=False)["Weekday hours"].sum()
            st.subheader("Ownership totals by level")
            st.dataframe(totals, use_container_width=True, hide_index=True)
            st.metric("Current / final queue weekday hours", round(df.iloc[-1]["Weekday hours"], 2))
            st.download_button("Download ownership timeline (CSV)", df.to_csv(index=False).encode("utf-8"),
                               file_name=number + "_ownership.csv", mime="text/csv")
            st.info("Ownership time is not hands-on work time. Validate audited group IDs and missing events before management reporting.")
        except requests.HTTPError as e:
            st.error(f"ServiceNow API request failed: {e}. Check table permissions for task, sys_audit and sys_user_group.")
        except Exception as e:
            st.error(f"Could not analyze ticket: {e}")
