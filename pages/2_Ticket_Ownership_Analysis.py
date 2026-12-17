import io
import re
import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="EAST Ownership", layout="wide")
st.title("EAST Ticket Ownership & Escalation Analysis")
st.caption("Weekdays only, excluding Saturday and Sunday. Days are fractional 24-hour weekdays, not hands-on working time.")
BASE="https://progress1.service-now.com"
GROUPS={"IT Supp: EAST - Delivery":"L1","IT Supp: EAST - Leads":"L2","IT Supp: System Access Requests":"Access","IT Supp: System Admins":"L3","IT Supp: ShareFile - CPQ":"L3","IT Supp: Quote to Invoice":"L3","IT Supp: Lead to Opp":"L3","IT Supp: Mulesoft Product Support":"L3","IT Supp: MuleSoft Product Support":"L3","IT Supp: EA Shared Services":"L3","IT Supp: CS/TS":"L3"}
ID_PATTERN=re.compile(r"^[0-9a-fA-F]{32}$")
def val(x):
    return str(x.get("value") or "") if isinstance(x,dict) else str(x or "")
def dt(x):
    return pd.to_datetime(val(x),errors="coerce")
def api(table,query,fields,limit):
    headers={"Accept":"application/json"}; auth=None
    if st.secrets.get("SN_API_KEY",""):
        headers["x-sn-apikey"]=st.secrets["SN_API_KEY"]
    elif st.secrets.get("SN_USERNAME","") and st.secrets.get("SN_PASSWORD",""):
        auth=(st.secrets["SN_USERNAME"],st.secrets["SN_PASSWORD"])
    else: raise RuntimeError("ServiceNow credentials missing from Streamlit Secrets")
    out=[]
    for offset in range(0,limit,200):
        size=min(200,limit-offset)
        r=requests.get(f"{BASE}/api/now/table/{table}",headers=headers,auth=auth,params={"sysparm_query":query,"sysparm_fields":fields,"sysparm_limit":size,"sysparm_offset":offset,"sysparm_display_value":"false"},timeout=45)
        r.raise_for_status(); batch=r.json().get("result",[]);out.extend(batch)
        if len(batch)<size:break
    return out
@st.cache_data(ttl=1800)
def resolve_ids(ids):
    mapping={}
    ids=sorted(set(x for x in ids if ID_PATTERN.fullmatch(x)))
    for i in range(0,len(ids),40):
        batch=ids[i:i+40]
        rows=api("sys_user_group","sys_idIN"+",".join(batch),"sys_id,name",len(batch))
        mapping.update({val(r.get("sys_id")):val(r.get("name")) for r in rows if val(r.get("name"))})
    return mapping
@st.cache_data(ttl=900)
def tickets(scope,days,cap):
    group_query="assignment_group.nameIN"+",".join(GROUPS)
    if scope=="Open":q="active=true^"+group_query
    else:
        cutoff=(pd.Timestamp.now()-pd.Timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        q="active=false^sys_updated_on>="+cutoff+"^"+group_query
    return api("task",q+"^ORDERBYDESCsys_updated_on","sys_id,number,sys_created_on,closed_at,active,assignment_group",cap)
@st.cache_data(ttl=1800)
def audit(key):
    return api("sys_audit","documentkey="+key+"^fieldname=assignment_group^ORDERBYsys_created_on","sys_created_on,oldvalue,newvalue",2000)
def days_between(a,b):
    if pd.isna(a) or pd.isna(b) or b<=a:return 0.0
    day=a.normalize();hours=0.0
    while day<b:
        nxt=day+pd.Timedelta(days=1)
        if day.weekday()<5:hours+=max(0,(min(b,nxt)-max(a,day)).total_seconds())/3600
        day=nxt
    return hours/24
def group_name(raw,names):
    raw=val(raw)
    if ID_PATTERN.fullmatch(raw):return names.get(raw,"Unknown group (unresolved ID)")
    return raw or "Unassigned"
def analyze(ticket,changes,names,now):
    number=val(ticket.get("number"));created=dt(ticket.get("sys_created_on"))
    active=val(ticket.get("active")).lower()=="true"
    end=now if active else dt(ticket.get("closed_at"))
    current=group_name(ticket.get("assignment_group"),names)
    result={"Ticket":number,"Opened On":created,"L1 Received":pd.NaT,"L1 Days":None,"L2 Received":pd.NaT,"L2 Days":None,"L3 Received":pd.NaT,"L3 Days":None,"Current Team":current,"Current Team Days":None,"Status":"Open" if active else "Closed","History Quality":"Missing history"}
    if pd.isna(created) or pd.isna(end) or end<created:
        result["History Quality"]="Missing created/closed date";return result,[]
    if len(changes)>=2000:
        result["History Quality"]="Audit limit reached";return result,[]
    events=[]
    for c in changes:
        when=dt(c.get("sys_created_on"))
        if pd.isna(when) or not(created<=when<=end):continue
        old=group_name(c.get("oldvalue"),names);new=group_name(c.get("newvalue"),names)
        events.append((when,old,new))
    events.sort(key=lambda e:e[0])
    if not events or events[0][1] in ("Unassigned","Unknown group (unresolved ID)"):
        result["History Quality"]="Initial assignment unknown";return result,[]
    start=created;group=events[0][1];segments=[];consistent=True
    for when,old,new in events:
        if old!=group or new=="Unknown group (unresolved ID)":consistent=False
        segments.append((start,when,group));start=when;group=new
    segments.append((start,end,group))
    if group!=current:consistent=False
    if not consistent:
        result["History Quality"]="Unresolved group or audit mismatch";return result,[]
    totals={"L1":0.0,"L2":0.0,"L3":0.0};detail=[]
    for a,b,g in segments:
        lvl=GROUPS.get(g,"Outside EAST / Other");d=days_between(a,b)
        if lvl in totals:
            totals[lvl]+=d;result[lvl+" Received"]=a
        detail.append({"Ticket":number,"Received":a,"Transferred / End":b,"Assignment Group":g,"Level":lvl,"Business Days":round(d,2)})
    for lvl in totals:result[lvl+" Days"]=round(totals[lvl],2)
    result["Current Team Days"]=round(days_between(segments[-1][0],end),2)
    result["History Quality"]="Reconstructed (review completeness)"
    return result,detail
with st.sidebar:
    scope=st.selectbox("Ticket population",["Open","Closed"])
    days=st.selectbox("Closed tickets updated within last",[30,90,180,365],index=1)
    cap=st.selectbox("Maximum tickets",[200,500,1000,2000],index=1)
    if st.button("Refresh API cache"):st.cache_data.clear();st.rerun()
st.info("Open tickets load by default up to the selected limit. Historical transfers outside the current listed groups may be missing. Unknown assignment groups are never guessed or counted as L1/L2/L3.")
try:
    with st.spinner("Retrieving tickets, audits and historical group names..."):
        population=tickets(scope,days,cap)
        histories={};ids=set()
        for t in population:
            changes=audit(val(t.get("sys_id")));histories[val(t.get("sys_id"))]=changes
            ids.add(val(t.get("assignment_group")))
            for c in changes:ids.update([val(c.get("oldvalue")),val(c.get("newvalue"))])
        names=resolve_ids(tuple(sorted(ids)))
    if not population:st.warning("No tickets returned.");st.stop()
    summaries=[];detail=[];failures=[];now=pd.Timestamp.now()
    for t in population:
        try:
            row,history=analyze(t,histories[val(t.get("sys_id"))],names,now)
            summaries.append(row);detail.extend(history)
        except Exception as e:failures.append(f"{val(t.get('number'))}: {type(e).__name__}: {e}")
    df=pd.DataFrame(summaries);timeline=pd.DataFrame(detail)
    if df.empty:st.error("No ticket histories processed. "+(failures[0] if failures else ""));st.stop()
    a,b,c=st.columns(3)
    a.metric("Tickets loaded",len(population));b.metric("Histories reconstructed",int(df["History Quality"].str.startswith("Reconstructed").sum()));c.metric("Unresolved group IDs",len([x for x in ids if ID_PATTERN.fullmatch(x) and x not in names]))
    if len(population)>=cap:st.warning("Ticket limit reached; report may be incomplete.")
    if failures:st.warning(f"{len(failures)} ticket(s) could not be analyzed. Example: {failures[0]}")
    q=st.text_input("Optional ticket-number filter").strip().upper()
    view=df[df["Ticket"].str.contains(q,regex=False)] if q else df
    st.subheader("Simple ticket ownership report")
    columns=["Ticket","Opened On","L1 Received","L1 Days","L2 Received","L2 Days","L3 Received","L3 Days","Current Team","Current Team Days","Status","History Quality"]
    st.dataframe(view[columns],use_container_width=True,hide_index=True)
    st.caption("Days exclude weekends. Repeated visits to a level are totaled; Received is the latest entry. Blank means unavailable, not zero.")
    with st.expander("View detailed transfer history"):
        if not timeline.empty:st.dataframe(timeline[timeline["Ticket"].isin(view["Ticket"])],use_container_width=True,hide_index=True)
    st.download_button("Download simple report CSV",view[columns].to_csv(index=False).encode("utf-8-sig"),"EAST_Ownership_Simple.csv","text/csv")
    if not timeline.empty:st.download_button("Download transfer history CSV",timeline[timeline["Ticket"].isin(view["Ticket"])].to_csv(index=False).encode("utf-8-sig"),"EAST_Transfer_History.csv","text/csv")
    try:
        import openpyxl
        buf=io.BytesIO()
        with pd.ExcelWriter(buf,engine="openpyxl") as w:
            view[columns].to_excel(w,index=False,sheet_name="Ownership")
            (timeline[timeline["Ticket"].isin(view["Ticket"])] if not timeline.empty else pd.DataFrame({"Note":["No verified history"]})).to_excel(w,index=False,sheet_name="Transfers")
        st.download_button("Download Excel",buf.getvalue(),"EAST_Ownership.xlsx","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except ImportError:st.caption("Excel requires openpyxl in requirements.txt. CSV downloads work without it.")
except Exception as e:st.error(f"ServiceNow retrieval failed: {type(e).__name__}: {e}")
