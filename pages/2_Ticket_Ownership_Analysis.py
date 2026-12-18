"""Independent EAST ownership page; replace only pages/2_Ticket_Ownership_Analysis.py.
Credentials remain in Streamlit Secrets: SN_USERNAME/SN_PASSWORD or SN_API_KEY.
"""
import io
import re
import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="EAST Ownership Analysis", layout="wide")
st.title("EAST Ticket Ownership & Escalation Analysis")
st.caption("Business days exclude Saturdays and Sundays. Fractional days use 24 hours per weekday; assignment time is not hands-on work time.")
BASE = "https://progress1.service-now.com"
LEVELS = {
    "IT Supp: EAST - Delivery": "L1", "IT Supp: EAST - Leads": "L2",
    "IT Supp: System Access Requests": "Access", "IT Supp: System Admins": "L3",
    "IT Supp: ShareFile - CPQ": "L3", "IT Supp: Quote to Invoice": "L3",
    "IT Supp: Lead to Opp": "L3", "IT Supp: Mulesoft Product Support": "L3",
    "IT Supp: EA Shared Services": "L3", "IT Supp: CS/TS": "L3",
}
SYS_ID = re.compile(r"^[a-fA-F0-9]{32}$")

def text(v):
    return str(v.get("value") or "") if isinstance(v, dict) else str(v or "")

def when(v):
    return pd.to_datetime(text(v), errors="coerce")

def normalized(name):
    name = text(name).strip()
    if name.casefold() == "it supp: mulesoft product support":
        return "IT Supp: Mulesoft Product Support"
    return name

def request(table, query, fields, limit):
    headers = {"Accept": "application/json"}
    auth = None
    if st.secrets.get("SN_USERNAME", "") and st.secrets.get("SN_PASSWORD", ""):
        auth = (st.secrets["SN_USERNAME"], st.secrets["SN_PASSWORD"])
    elif st.secrets.get("SN_API_KEY", ""):
        headers["x-sn-apikey"] = st.secrets["SN_API_KEY"]
    else:
        raise RuntimeError("ServiceNow credentials missing from Streamlit Secrets")
    output = []
    for offset in range(0, limit, 200):
        size = min(200, limit - offset)
        response = requests.get(f"{BASE}/api/now/table/{table}", headers=headers,
            auth=auth, params={"sysparm_query": query, "sysparm_fields": fields,
            "sysparm_display_value": "false", "sysparm_limit": size,
            "sysparm_offset": offset}, timeout=45)
        response.raise_for_status()
        batch = response.json().get("result", [])
        output.extend(batch)
        if len(batch) < size:
            break
    return output

@st.cache_data(ttl=1800)
def approved_groups():
    # Resolve exact approved group records, including MuleSoft spelling variations.
    records = request("sys_user_group", "nameIN" + ",".join(n for n in LEVELS if "Mulesoft" not in n), "sys_id,name", 200)
    records += request("sys_user_group", "nameLIKEmulesoft", "sys_id,name", 200)
    groups = {}
    for record in records:
        name = normalized(record.get("name"))
        if name in LEVELS:
            groups[text(record.get("sys_id"))] = name
    return groups

@st.cache_data(ttl=900)
def load_tickets(scope, days, limit, group_ids):
    # sys_id filtering avoids relying on case-sensitive assignment_group.nameIN matching.
    base_query = "assignment_groupIN" + ",".join(group_ids)
    if scope == "Open":
        query = "active=true^" + base_query
    else:
        cutoff = (pd.Timestamp.now() - pd.Timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        query = "active=false^sys_updated_on>=" + cutoff + "^" + base_query
    return request("task", query + "^ORDERBYDESCsys_updated_on",
                   "sys_id,number,sys_created_on,closed_at,active,assignment_group,assigned_to", limit)

@st.cache_data(ttl=1800)
def load_audit(sys_id):
    return request("sys_audit", "documentkey=" + sys_id +
                   "^fieldnameINassignment_group,assigned_to^ORDERBYsys_created_on",
                   "fieldname,oldvalue,newvalue,sys_created_on", 2000)

@st.cache_data(ttl=1800)
def resolve_ids(table, ids):
    mapping = {}
    ids = sorted({x for x in ids if SYS_ID.fullmatch(x)})
    for pos in range(0, len(ids), 40):
        batch = ids[pos:pos+40]
        for row in request(table, "sys_idIN" + ",".join(batch), "sys_id,name", len(batch)):
            if text(row.get("name")):
                mapping[text(row.get("sys_id"))] = text(row.get("name"))
    return mapping

def resolve(raw, mapping):
    raw = text(raw)
    if not raw:
        return "Unassigned"
    return mapping.get(raw) if SYS_ID.fullmatch(raw) else raw

def business_days(a, b):
    if pd.isna(a) or pd.isna(b) or b <= a:
        return 0.0
    day, hours = a.normalize(), 0.0
    while day < b:
        nxt = day + pd.Timedelta(days=1)
        if day.weekday() < 5:
            hours += max(0.0, (min(b, nxt) - max(a, day)).total_seconds()) / 3600
        day = nxt
    return hours / 24

COLS = ["Ticket", "Opened On", "L1 Received", "L1 Days", "L2 Received", "L2 Days",
        "L3 Received", "L3 Days", "Current Team", "Assigned To", "Current Team Days",
        "Person Assigned On", "Person Days", "Status", "History Quality"]
DETAIL = ["Ticket", "Received", "Transferred / End", "Assignment Group", "Level", "Assigned To", "Business Days"]

def analyze(ticket, audits, group_names, person_names, now):
    created = when(ticket.get("sys_created_on"))
    active = text(ticket.get("active")).lower() == "true"
    end = now if active else when(ticket.get("closed_at"))
    group = resolve(ticket.get("assignment_group"), group_names)
    person = resolve(ticket.get("assigned_to"), person_names)
    result = dict.fromkeys(COLS)
    result.update({"Ticket": text(ticket.get("number")), "Opened On": created,
                   "Current Team": normalized(group) if group else "Unknown group",
                   "Assigned To": person or "Unknown assignee",
                   "Status": "Open" if active else "Closed", "History Quality": "Unverified"})
    if pd.isna(created) or pd.isna(end) or end < created:
        result["History Quality"] = "Missing creation/closure timestamp"
        return result, []
    if len(audits) >= 2000:
        result["History Quality"] = "Audit limit reached"
        return result, []
    changes = {"assignment_group": [], "assigned_to": []}
    for item in audits:
        field = text(item.get("fieldname"))
        at = when(item.get("sys_created_on"))
        if field not in changes or pd.isna(at) or at < created or at > end:
            continue
        mapping = group_names if field == "assignment_group" else person_names
        changes[field].append((at, resolve(item.get("oldvalue"), mapping),
                                resolve(item.get("newvalue"), mapping)))
    for entries in changes.values():
        entries.sort(key=lambda e: e[0])

    def build_events(field, current):
        entries = changes[field]
        if not entries or entries[0][1] is None:
            return None
        prior = entries[0][1]
        events = [(created, prior)]
        for at, old, new in entries:
            if old != prior or new is None:
                return None
            events.append((at, new))
            prior = new
        return events if prior == current else None

    groups = build_events("assignment_group", group)
    people = build_events("assigned_to", person)
    if groups is None:
        result["History Quality"] = "Group audit incomplete or inconsistent"
        return result, []
    # A group segment may contain several analyst assignments. Split at both kinds of change.
    boundaries = sorted(set([created, end] + [t for t, _ in groups] +
                            ([t for t, _ in people] if people else [])))
    gi = pi = 0
    totals = {"L1": 0.0, "L2": 0.0, "L3": 0.0}
    details = []
    for a, b in zip(boundaries, boundaries[1:]):
        while gi + 1 < len(groups) and groups[gi+1][0] <= a:
            gi += 1
        if people:
            while pi + 1 < len(people) and people[pi+1][0] <= a:
                pi += 1
        name = normalized(groups[gi][1])
        level = LEVELS.get(name)
        if level is None:
            continue  # No outside groups in displayed history or exports.
        analyst = people[pi][1] if people else "History unavailable"
        days = business_days(a, b)
        if level in totals:
            totals[level] += days
            # Only update received timestamp when the group itself changed.
            if a == created or any(t == a and LEVELS.get(normalized(g)) == level for t, g in groups):
                result[level + " Received"] = a
        details.append({"Ticket": result["Ticket"], "Received": a,
                        "Transferred / End": b, "Assignment Group": name,
                        "Level": level, "Assigned To": analyst, "Business Days": round(days, 2)})
    for level, days in totals.items():
        result[level + " Days"] = round(days, 2)
    result["Current Team Days"] = round(business_days(groups[-1][0], end), 2)
    if people:
        result["Person Assigned On"] = people[-1][0]
        result["Person Days"] = round(business_days(people[-1][0], end), 2)
        result["History Quality"] = "Group and person history reconstructed (review completeness)"
    else:
        result["History Quality"] = "Group reconstructed; person history unavailable"
    return result, details

with st.sidebar:
    scope = st.selectbox("Ticket population", ["Open", "Closed"])
    days = st.selectbox("Closed tickets updated within last", [30, 90, 180, 365], index=1)
    cap = st.selectbox("Maximum tickets", [200, 500, 1000, 2000], index=1)
    if st.button("Refresh API cache"):
        st.cache_data.clear()
        st.rerun()
st.info("Tickets are retrieved using verified ServiceNow assignment-group IDs. Only the 10 approved groups appear in reports. Open tickets are not restricted by update date, but the maximum ticket limit still applies.")
try:
    with st.spinner("Resolving approved groups and loading ticket histories..."):
        approved = approved_groups()
        mulesoft = [(key, name) for key, name in approved.items() if name == "IT Supp: Mulesoft Product Support"]
        if not mulesoft:
            st.error("Mulesoft Product Support was not found in the ServiceNow group lookup. Do not rely on the ticket count until its exact group record and API permissions are verified.")
        st.caption(f"Approved groups resolved: {len(set(approved.values()))} of 10; MuleSoft group records: {len(mulesoft)}")
        if not approved:
            st.stop()
        population = load_tickets(scope, days, cap, tuple(sorted(approved)))
        if not population:
            st.warning("No tickets returned for these groups.")
            st.stop()
        histories, group_ids, person_ids = {}, set(approved), set()
        for ticket in population:
            key = text(ticket.get("sys_id"))
            histories[key] = load_audit(key)
            group_ids.add(text(ticket.get("assignment_group")))
            person_ids.add(text(ticket.get("assigned_to")))
            for item in histories[key]:
                target = group_ids if text(item.get("fieldname")) == "assignment_group" else person_ids
                target.update((text(item.get("oldvalue")), text(item.get("newvalue"))))
        group_names = resolve_ids("sys_user_group", tuple(sorted(group_ids)))
        group_names.update(approved)
        person_names = resolve_ids("sys_user", tuple(sorted(person_ids)))
    summaries, details, errors = [], [], []
    now = pd.Timestamp.now()
    for ticket in population:
        try:
            summary, periods = analyze(ticket, histories[text(ticket.get("sys_id"))], group_names, person_names, now)
            summaries.append(summary)
            details.extend(periods)
        except Exception as exc:
            errors.append(f"{text(ticket.get('number'))}: {type(exc).__name__}: {exc}")
    df = pd.DataFrame(summaries, columns=COLS)
    detail_df = pd.DataFrame(details, columns=DETAIL)
    if df.empty:
        st.error("No tickets analyzed. " + (errors[0] if errors else ""))
        st.stop()
    a, b, c = st.columns(3)
    a.metric("Tickets loaded", len(population))
    b.metric("MuleSoft tickets", int((df["Current Team"] == "IT Supp: Mulesoft Product Support").sum()))
    c.metric("Group histories reconstructed", int(df["History Quality"].str.contains("reconstructed", case=False).sum()))
    if len(population) >= cap:
        st.warning("Ticket limit reached. Increase the maximum for broader coverage.")
    if errors:
        st.warning(f"{len(errors)} ticket(s) failed analysis. Example: {errors[0]}")
    filter_text = st.text_input("Optional ticket number filter").strip().upper()
    view = df[df["Ticket"].str.contains(filter_text, regex=False)] if filter_text else df
    st.subheader("Ticket ownership summary")
    st.dataframe(view, use_container_width=True, hide_index=True)
    st.caption("Person Days measures the current assignee's latest assignment period, not active work. Missing history is not treated as zero.")
    selected_details = detail_df[detail_df["Ticket"].isin(view["Ticket"])]
    with st.expander("Approved group and assignee assignment periods"):
        st.dataframe(selected_details, use_container_width=True, hide_index=True)
    st.download_button("Download ownership summary CSV", view.to_csv(index=False).encode("utf-8-sig"),
                       "EAST_Ownership_Summary.csv", "text/csv")
    st.download_button("Download assignment periods CSV", selected_details.to_csv(index=False).encode("utf-8-sig"),
                       "EAST_Assignment_Periods.csv", "text/csv")
    try:
        import openpyxl
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            view.to_excel(writer, index=False, sheet_name="Summary")
            selected_details.to_excel(writer, index=False, sheet_name="Assignment Periods")
        st.download_button("Download Excel", buffer.getvalue(), "EAST_Ownership.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except ImportError:
        st.caption("Excel requires openpyxl in requirements.txt; CSV downloads work without it.")
except Exception as exc:
    st.error(f"ServiceNow data load failed: {type(exc).__name__}: {exc}")
