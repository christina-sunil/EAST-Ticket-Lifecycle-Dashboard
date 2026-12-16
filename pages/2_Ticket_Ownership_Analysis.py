import io
import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="EAST Ownership", layout="wide")
st.title("EAST Ticket Ownership & Escalation Analysis")
st.caption("Weekdays only (Mon-Fri), 24 hours per weekday. Ownership time is not hands-on work time.")
BASE = "https://progress1.service-now.com"
GROUPS = {"IT Supp: EAST - Delivery":"L1", "IT Supp: EAST - Leads":"L2", "IT Supp: System Access Requests":"Access", "IT Supp: System Admins":"L3", "IT Supp: ShareFile - CPQ":"L3", "IT Supp: Quote to Invoice":"L3", "IT Supp: Lead to Opp":"L3", "IT Supp: Mulesoft Product Support":"L3", "IT Supp: EA Shared Services":"L3", "IT Supp: CS/TS":"L3"}

def val(x):
    return str(x.get("value") or "") if isinstance(x,dict) else str(x or "")

def date(x):
    return pd.to_datetime(val(x),errors="coerce")

def api(table, query, fields, limit):
    headers={"Accept":"application/json"}
    auth=None
    if st.secrets.get("SN_API_KEY", ""):
        headers["x-sn-apikey"]=st.secrets["SN_API_KEY"]
    elif st.secrets.get("SN_USERNAME", "") and st.secrets.get("SN_PASSWORD", ""):
        auth=(st.secrets["SN_USERNAME"],st.secrets["SN_PASSWORD"])
    else:
        raise RuntimeError("Configure SN_USERNAME and SN_PASSWORD or SN_API_KEY in Streamlit Secrets")
    result=[]
    for offset in range(0,limit,200):
        size=min(200,limit-offset)
        r=requests.get(f"{BASE}/api/now/table/{table}",headers=headers,auth=auth,params={"sysparm_query":query,"sysparm_fields":fields,"sysparm_limit":size,"sysparm_offset":offset,"sysparm_display_value":"false"},timeout=45)
        r.raise_for_status()
        batch=r.json().get("result",[])
        result.extend(batch)
        if len(batch)<size: break
    return result

@st.cache_data(ttl=1800)
def groups_by_id():
    return {val(r["sys_id"]):val(r["name"]) for r in api("sys_user_group","nameIN"+",".join(GROUPS),"sys_id,name",200)}

@st.cache_data(ttl=900)
def tickets(scope,days,limit):
    group_query="assignment_group.nameIN"+",".join(GROUPS)
    if scope=="Open": q="active=true^"+group_query
    else:
        cutoff=(pd.Timestamp.now()-pd.Timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        q="active=false^sys_updated_on>="+cutoff+"^"+group_query
    return api("task",q+"^ORDERBYDESCsys_updated_on","sys_id,number,sys_created_on,closed_at,active,assignment_group",limit)

@st.cache_data(ttl=1800)
def audit(key):
    return api("sys_audit","documentkey="+key+"^fieldname=assignment_group^ORDERBYsys_created_on","oldvalue,newvalue,sys_created_on",2000)

def weekdays(a,b):
    if pd.isna(a) or pd.isna(b) or b<=a: return 0.0
    day=a.normalize(); hours=0.0
    while day<b:
        next_day=day+pd.Timedelta(days=1)
        if day.weekday()<5:
            hours+=max(0,(min(b,next_day)-max(a,day)).total_seconds())/3600
        day=next_day
    return hours

def analyze(t,names,now):
    number=val(t.get("number")); created=date(t.get("sys_created_on"))
    active=val(t.get("active")).lower()=="true"
    end=now if active else date(t.get("closed_at"))
    current=names.get(val(t.get("assignment_group")),val(t.get("assignment_group")))
    summary={"Ticket":number,"Status":"Open" if active else "Closed","Created":created,"Current Group":current,"Current Level":GROUPS.get(current,"Other"),"Current Queue Received":pd.NaT,"Current Queue Days":None,"Total Age Days":None,"L1 Received":pd.NaT,"L1 Transferred":pd.NaT,"L1 Days":None,"L2 Received":pd.NaT,"L2 Transferred":pd.NaT,"L2 Days":None,"L3 Received":pd.NaT,"L3 Transferred":pd.NaT,"L3 Days":None,"L1 to L2":0,"L2 to L3":0,"History Quality":"Missing history"}
    if pd.isna(created) or pd.isna(end) or end<created:
        summary["History Quality"]="Missing creation or closure timestamp"
        return summary,[]
    summary["Total Age Days"]=round(weekdays(created,end)/24,2)
    rows=audit(val(t.get("sys_id")))
    if len(rows)>=2000:
        summary["History Quality"]="Audit row limit reached"
        return summary,[]
    events=[]
    for r in rows:
        when=date(r.get("sys_created_on"))
        if pd.isna(when) or when<created or when>end: continue
        old=names.get(val(r.get("oldvalue")),val(r.get("oldvalue")))
        new=names.get(val(r.get("newvalue")),val(r.get("newvalue")))
        events.append((when,old,new))
    events.sort(key=lambda e:e[0])
    if not events or not events[0][1]: return summary,[]
    start=created; group=events[0][1]; segments=[]; consistent=True
    for when,old,new in events:
        if old!=group or not new: consistent=False
        segments.append((start,when,group))
        if GROUPS.get(group)=="L1" and GROUPS.get(new)=="L2": summary["L1 to L2"]+=1
        if GROUPS.get(group)=="L2" and GROUPS.get(new)=="L3": summary["L2 to L3"]+=1
        start=when;group=new
    segments.append((start,end,group))
    if group!=current: consistent=False
    if not consistent:
        summary["History Quality"]="Audit continuity mismatch"
        return summary,[]
    totals={"L1":0,"L2":0,"L3":0}; details=[]
    for i,(a,b,g) in enumerate(segments):
        level=GROUPS.get(g,"Other"); hrs=weekdays(a,b)
        if level in totals:
            totals[level]+=hrs
            summary[level+" Received"]=a
            if i<len(segments)-1: summary[level+" Transferred"]=b
        details.append({"Ticket":number,"Received":a,"Transferred / End":b,"Assignment Group":g,"Level":level,"Weekday Hours":round(hrs,2),"Weekday Days":round(hrs/24,2)})
    for level,h in totals.items(): summary[level+" Days"]=round(h/24,2)
    summary["Current Queue Received"]=segments[-1][0]
    summary["Current Queue Days"]=round(weekdays(segments[-1][0],end)/24,2)
    summary["History Quality"]="Reconstructed (review completeness)"
    return summary,details

with st.sidebar:
    scope=st.selectbox("Ticket population",["Open","Closed"])
    days=st.selectbox("Closed tickets updated within last",[30,90,180,365],index=1)
    limit=st.selectbox("Maximum tickets",[200,500,1000,2000],index=1)
    if st.button("Refresh API cache"):
        st.cache_data.clear();st.rerun()
st.info("Open tickets load by default with no date cutoff, up to the selected limit. Closed tickets are limited by recent updates. Tickets transferred outside the configured groups are not included. Dates without reliable audit history remain blank.")
try:
    with st.spinner("Loading tickets and assignment history..."):
        population=tickets(scope,days,limit)
        names=groups_by_id()
    if not population:
        st.warning("No tickets returned for this selection.");st.stop()
    summaries=[]; details=[]; failures=[]; now=pd.Timestamp.now()
    bar=st.progress(0)
    for i,t in enumerate(population):
        try:
            row,events=analyze(t,names,now)
            summaries.append(row);details.extend(events)
        except Exception as e:
            failures.append(f"{val(t.get('number'))}: {type(e).__name__}: {e}")
        bar.progress((i+1)/len(population))
    bar.empty()
    df=pd.DataFrame(summaries); timeline=pd.DataFrame(details)
    if df.empty:
        st.error("No records analyzed. " +(failures[0] if failures else ""));st.stop()
    valid=df["History Quality"].str.startswith("Reconstructed")
    c1,c2,c3,c4=st.columns(4)
    c1.metric("Tickets loaded",len(population));c2.metric("Histories reconstructed",int(valid.sum()))
    c3.metric("L1 to L2 movements",int(df.loc[valid,"L1 to L2"].sum()))
    c4.metric("L2 to L3 movements",int(df.loc[valid,"L2 to L3"].sum()))
    if len(population)>=limit: st.warning("Ticket limit reached; increase it for wider coverage.")
    if failures: st.warning(f"{len(failures)} API/history failures. Example: {failures[0]}")
    q=st.text_input("Optional ticket-number filter").strip().upper()
    view=df[df["Ticket"].str.contains(q,regex=False)] if q else df
    st.subheader("Ticket ownership and received dates")
    st.dataframe(view,use_container_width=True,hide_index=True)
    st.caption("For repeated visits, Received/Transferred show the latest period at that level. The full history is below. Blank means unverified, not zero.")
    st.subheader("Complete available assignment timeline")
    if not timeline.empty: st.dataframe(timeline[timeline["Ticket"].isin(view["Ticket"])],use_container_width=True,hide_index=True)
    st.download_button("Download summary CSV",view.to_csv(index=False).encode("utf-8-sig"),"EAST_Ownership_Summary.csv","text/csv")
    if not timeline.empty: st.download_button("Download timeline CSV",timeline[timeline["Ticket"].isin(view["Ticket"])].to_csv(index=False).encode("utf-8-sig"),"EAST_Ownership_Timeline.csv","text/csv")
    try:
        import openpyxl
        buf=io.BytesIO()
        with pd.ExcelWriter(buf,engine="openpyxl") as writer:
            view.to_excel(writer,index=False,sheet_name="Ownership")
            (timeline[timeline["Ticket"].isin(view["Ticket"])] if not timeline.empty else pd.DataFrame({"Note":["No verified history"]})).to_excel(writer,index=False,sheet_name="Timeline")
        st.download_button("Download Excel",buf.getvalue(),"EAST_Ownership.xlsx","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except ImportError:
        st.caption("Excel export needs openpyxl in requirements.txt. CSV exports are available now.")
except Exception as e:
    st.error(f"ServiceNow data load failed: {type(e).__name__}: {e}")
