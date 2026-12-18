"""EAST ownership analysis: standalone Streamlit page, no changes to main dashboard.
Requires Streamlit Secrets SN_USERNAME/SN_PASSWORD (preferred) or SN_API_KEY.
"""
import io
import re
import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="EAST Ownership Analysis", layout="wide")
st.title("EAST Ticket Ownership & Escalation Analysis")
st.caption("Weekends excluded. Durations are fractional business days (24 hours per weekday), not actual work effort.")
URL = "https://progress1.service-now.com"
APPROVED = {
    "IT Supp: EAST - Delivery": "L1", "IT Supp: EAST - Leads": "L2",
    "IT Supp: System Access Requests": "Access", "IT Supp: System Admins": "L3",
    "IT Supp: ShareFile - CPQ": "L3", "IT Supp: Quote to Invoice": "L3",
    "IT Supp: Lead to Opp": "L3", "IT Supp: Mulesoft Product Support": "L3",
    "IT Supp: EA Shared Services": "L3", "IT Supp: CS/TS": "L3",
}
HEX = re.compile(r"^[a-fA-F0-9]{32}$")

def value(x):
    return str(x.get("value") or "") if isinstance(x, dict) else str(x or "")

def date(x):
    return pd.to_datetime(value(x), errors="coerce")

def clean_group(x):
    s = re.sub(r"\s+", " ", value(x).replace("==", "").strip())
    for approved in APPROVED:
        if s.casefold() == approved.casefold():
            return approved
    return s

def request(table, query, fields, max_rows):
    headers = {"Accept": "application/json"}
    auth = None
    if st.secrets.get("SN_USERNAME", "") and st.secrets.get("SN_PASSWORD", ""):
        auth = (st.secrets["SN_USERNAME"], st.secrets["SN_PASSWORD"])
    elif st.secrets.get("SN_API_KEY", ""):
        headers["x-sn-apikey"] = st.secrets["SN_API_KEY"]
    else:
        raise RuntimeError("ServiceNow credentials are missing from Streamlit Secrets")
    rows = []
    for offset in range(0, max_rows, 200):
        limit = min(200, max_rows-offset)
        r = requests.get(f"{URL}/api/now/table/{table}", headers=headers, auth=auth,
            params={"sysparm_query": query, "sysparm_fields": fields,
                    "sysparm_display_value": "false", "sysparm_limit": limit,
                    "sysparm_offset": offset}, timeout=50)
        r.raise_for_status()
        batch = r.json().get("result", [])
        rows.extend(batch)
        if len(batch) < limit:
            break
    return rows

@st.cache_data(ttl=1800)
def lookup_groups():
    # Query the nine known names and separately discover MuleSoft, including literal == markers.
    regular = [g for g in APPROVED if "mulesoft" not in g.casefold()]
    records = request("sys_user_group", "nameIN" + ",".join(regular), "sys_id,name", 300)
    records += request("sys_user_group", "nameLIKEmulesoft", "sys_id,name", 500)
    resolved = {}
    candidates = []
    for r in records:
        raw = value(r.get("name"))
        name = clean_group(raw)
        if "mulesoft" in raw.casefold():
            candidates.append(raw)
        if name in APPROVED:
            resolved[value(r.get("sys_id"))] = name
    return resolved, sorted(set(candidates))

@st.cache_data(ttl=900)
def load_population(scope, days, limit, group_ids):
    # Match the original dashboard's incident and sc_req_item sources, not a task-only pull.
    base = "active=true" if scope == "Open" else "active=false^sys_updated_on>=" + (
        pd.Timestamp.now()-pd.Timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    # Include exact approved group IDs, avoiding spelling differences in display names.
    group_clause = "assignment_groupIN" + ",".join(group_ids)
    fields = "sys_id,number,sys_created_on,closed_at,active,assignment_group,assigned_to"
    all_rows, stats, problems = [], {}, []
    for table, prefix, klass in (("sc_req_item", "RITM", "sc_req_item"),
                                  ("incident", "INC", "incident")):
        query = base + "^" + group_clause + "^ORDERBYDESCsys_updated_on"
        try:
            found = request(table, query, fields, limit)
        except requests.HTTPError as exc:
            # Some ServiceNow accounts deny sc_req_item but permit the task parent table.
            problems.append(f"{table}: {exc}; trying task fallback")
            try:
                found = request("task", base + "^sys_class_name=" + klass + "^" + group_clause +
                                "^ORDERBYDESCsys_updated_on", fields, limit)
            except requests.HTTPError as fallback:
                problems.append(f"{table} task fallback failed: {fallback}")
                found = []
        found = [r for r in found if value(r.get("number")).startswith(prefix)]
        stats[table] = len(found)
        all_rows.extend(found)
    unique = {value(r.get("sys_id")): r for r in all_rows if value(r.get("sys_id"))}
    return list(unique.values()), stats, problems

@st.cache_data(ttl=1800)
def audit(key):
    return request("sys_audit", "documentkey=" + key +
                   "^fieldnameINassignment_group,assigned_to^ORDERBYsys_created_on",
                   "fieldname,oldvalue,newvalue,sys_created_on", 2000)

@st.cache_data(ttl=1800)
def names_for(table, ids):
    mapping = {}
    ids = sorted(set(x for x in ids if HEX.fullmatch(x)))
    for start in range(0, len(ids), 40):
        batch = ids[start:start+40]
        for row in request(table, "sys_idIN" + ",".join(batch), "sys_id,name", len(batch)):
            if value(row.get("name")):
                mapping[value(row.get("sys_id"))] = value(row.get("name"))
    return mapping

def display(raw, mapping, group=False):
    raw = value(raw)
    if not raw:
        return "Unassigned"
    found = mapping.get(raw) if HEX.fullmatch(raw) else raw
    if found is None:
        return None
    return clean_group(found) if group else found

def weekdays(a, b):
    if pd.isna(a) or pd.isna(b) or b <= a:
        return 0.0
    d, hours = a.normalize(), 0.0
    while d < b:
        following = d + pd.Timedelta(days=1)
        if d.weekday() < 5:
            hours += max(0, (min(b, following)-max(a, d)).total_seconds()) / 3600
        d = following
    return hours/24

SUMMARY = ["Ticket", "Opened On", "L1 Received", "L1 Days", "L2 Received", "L2 Days",
           "L3 Received", "L3 Days", "Current Team", "Assigned To", "Current Team Days",
           "Person Assigned On", "Person Days", "Status", "History Quality"]
DETAIL = ["Ticket", "Received", "Transferred / End", "Assignment Group", "Level",
          "Assigned To", "Business Days"]

def analyze(t, events, groups, people, now):
    created = date(t.get("sys_created_on"))
    active = value(t.get("active")).lower() == "true"
    end = now if active else date(t.get("closed_at"))
    current_group = display(t.get("assignment_group"), groups, True)
    current_person = display(t.get("assigned_to"), people)
    result = dict.fromkeys(SUMMARY)
    result.update({"Ticket": value(t.get("number")), "Opened On": created,
                   "Current Team": current_group or "Unknown group",
                   "Assigned To": current_person or "Unknown assignee",
                   "Status": "Open" if active else "Closed", "History Quality": "Unverified"})
    if pd.isna(created) or pd.isna(end) or end < created:
        result["History Quality"] = "Missing creation or closure timestamp"
        return result, []
    if len(events) >= 2000:
        result["History Quality"] = "Audit limit reached"
        return result, []
    changes = {"assignment_group": [], "assigned_to": []}
    for e in events:
        field, at = value(e.get("fieldname")), date(e.get("sys_created_on"))
        if field not in changes or pd.isna(at) or not created <= at <= end:
            continue
        mapping = groups if field == "assignment_group" else people
        is_group = field == "assignment_group"
        changes[field].append((at, display(e.get("oldvalue"), mapping, is_group),
                               display(e.get("newvalue"), mapping, is_group)))
    for entries in changes.values():
        entries.sort(key=lambda e: e[0])

    def history(field, current):
        entries = changes[field]
        if not entries or entries[0][1] is None:
            return None
        previous = entries[0][1]
        timeline = [(created, previous)]
        for at, old, new in entries:
            if old != previous or new is None:
                return None
            timeline.append((at, new))
            previous = new
        return timeline if previous == current else None

    gh = history("assignment_group", current_group)
    ph = history("assigned_to", current_person)
    if gh is None:
        result["History Quality"] = "Group audit incomplete; ownership not verified"
        return result, []
    boundaries = sorted(set([created, end] + [x[0] for x in gh] +
                            ([x[0] for x in ph] if ph else [])))
    gi = pi = 0
    totals = {"L1": 0.0, "L2": 0.0, "L3": 0.0}
    detail = []
    for a, b in zip(boundaries, boundaries[1:]):
        while gi+1 < len(gh) and gh[gi+1][0] <= a:
            gi += 1
        if ph:
            while pi+1 < len(ph) and ph[pi+1][0] <= a:
                pi += 1
        group = gh[gi][1]
        level = APPROVED.get(group)
        if level is None:
            continue
        person = ph[pi][1] if ph else "History unavailable"
        duration = weekdays(a, b)
        if level in totals:
            totals[level] += duration
            if a == created or any(time == a and APPROVED.get(name) == level for time, name in gh):
                result[level + " Received"] = a
        detail.append({"Ticket": result["Ticket"], "Received": a,
                       "Transferred / End": b, "Assignment Group": group,
                       "Level": level, "Assigned To": person,
                       "Business Days": round(duration, 2)})
    for level, duration in totals.items():
        result[level + " Days"] = round(duration, 2)
    result["Current Team Days"] = round(weekdays(gh[-1][0], end), 2)
    if ph:
        result["Person Assigned On"] = ph[-1][0]
        result["Person Days"] = round(weekdays(ph[-1][0], end), 2)
        result["History Quality"] = "Group and person history reconstructed (review completeness)"
    else:
        result["History Quality"] = "Group reconstructed; person history unavailable"
    return result, detail

with st.sidebar:
    scope = st.selectbox("Ticket population", ["Open", "Closed"])
    days = st.selectbox("Closed tickets updated within last", [30, 90, 180, 365], index=1)
    limit = st.selectbox("Maximum tickets per source", [500, 1000, 2000, 5000], index=0)
    if st.button("Refresh API cache"):
        st.cache_data.clear()
        st.rerun()
st.info("Tickets are loaded separately from incident and sc_req_item, matching the existing dashboard's population approach. Only approved groups appear in the reports. Open tickets have no update-date cutoff.")
try:
    with st.spinner("Resolving ServiceNow groups and retrieving tickets..."):
        approved_ids, mule_candidates = lookup_groups()
        resolved = set(approved_ids.values())
        st.caption(f"Approved groups resolved: {len(resolved)} of 10; MuleSoft records: {sum('Mulesoft' in x for x in resolved)}")
        if "IT Supp: Mulesoft Product Support" not in resolved:
            st.error("MuleSoft group not resolved. Candidate group names returned: " +
                     (", ".join(mule_candidates) if mule_candidates else "none") +
                     ". Counts cannot yet be considered complete.")
        if not approved_ids:
            st.stop()
        population, source_counts, problems = load_population(scope, days, limit, tuple(sorted(approved_ids)))
    a, b, c, d = st.columns(4)
    a.metric("Tickets loaded", len(population))
    b.metric("RITMs", source_counts.get("sc_req_item", 0))
    c.metric("Incidents", source_counts.get("incident", 0))
    d.metric("MuleSoft group records", sum(n == "IT Supp: Mulesoft Product Support" for n in approved_ids.values()))
    if problems:
        st.warning("Source access: " + " | ".join(problems))
    if any(count >= limit for count in source_counts.values()):
        st.warning("A source reached the selected limit; increase Maximum tickets per source.")
    if not population:
        st.warning("No tickets returned. Check group lookup and table access.")
        st.stop()
    with st.spinner("Loading assignment histories and names..."):
        audits, group_ids, person_ids = {}, set(approved_ids), set()
        for ticket in population:
            key = value(ticket.get("sys_id"))
            audits[key] = audit(key)
            group_ids.add(value(ticket.get("assignment_group")))
            person_ids.add(value(ticket.get("assigned_to")))
            for item in audits[key]:
                target = group_ids if value(item.get("fieldname")) == "assignment_group" else person_ids
                target.update((value(item.get("oldvalue")), value(item.get("newvalue"))))
        group_names = names_for("sys_user_group", tuple(sorted(group_ids)))
        group_names.update(approved_ids)
        person_names = names_for("sys_user", tuple(sorted(person_ids)))
    summaries, details, errors = [], [], []
    now = pd.Timestamp.now()
    for ticket in population:
        try:
            summary, periods = analyze(ticket, audits[value(ticket.get("sys_id"))], group_names, person_names, now)
            summaries.append(summary)
            details.extend(periods)
        except Exception as exc:
            errors.append(f"{value(ticket.get('number'))}: {type(exc).__name__}: {exc}")
    df = pd.DataFrame(summaries, columns=SUMMARY)
    movements = pd.DataFrame(details, columns=DETAIL)
    st.metric("MuleSoft tickets loaded", int((df["Current Team"] == "IT Supp: Mulesoft Product Support").sum()))
    st.metric("Histories reconstructed", int(df["History Quality"].str.contains("reconstructed", case=False).sum()))
    if errors:
        st.warning(f"{len(errors)} ticket histories failed. Example: {errors[0]}")
    filter_number = st.text_input("Optional ticket number filter").strip().upper()
    view = df[df["Ticket"].str.contains(filter_number, regex=False)] if filter_number else df
    st.subheader("Ticket ownership summary")
    st.dataframe(view, use_container_width=True, hide_index=True)
    st.caption("Blank durations indicate incomplete history. Person Days is assignment duration, not actual work time.")
    filtered_movements = movements[movements["Ticket"].isin(view["Ticket"])]
    with st.expander("Approved group and assignee periods"):
        st.dataframe(filtered_movements, use_container_width=True, hide_index=True)
    st.download_button("Download ownership summary CSV", view.to_csv(index=False).encode("utf-8-sig"),
                       "EAST_Ownership_Summary.csv", "text/csv")
    st.download_button("Download assignment periods CSV", filtered_movements.to_csv(index=False).encode("utf-8-sig"),
                       "EAST_Assignment_Periods.csv", "text/csv")
    try:
        import openpyxl
        output = io.BytesIO()
        with pd.ExcelWriter(output, engine="openpyxl") as writer:
            view.to_excel(writer, index=False, sheet_name="Summary")
            filtered_movements.to_excel(writer, index=False, sheet_name="Assignment Periods")
        st.download_button("Download Excel", output.getvalue(), "EAST_Ownership.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except ImportError:
        st.caption("Excel export needs openpyxl in requirements.txt; CSV downloads work without it.")
except Exception as exc:
    st.error(f"ServiceNow retrieval failed: {type(exc).__name__}: {exc}")
