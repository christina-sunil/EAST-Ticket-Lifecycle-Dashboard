import io
import pandas as pd
import requests
import streamlit as st

st.set_page_config(page_title="EAST Ownership", layout="wide")
st.title("EAST Ticket Ownership & Escalation Analysis")
st.caption("Business days exclude Saturday and Sunday. Partial weekdays are measured as fractions of 24 hours. Ownership is not active work time.")
BASE="https://progress1.service-now.com"
GROUPS={"IT Supp: EAST - Delivery":"L1","IT Supp: EAST - Leads":"L2","IT Supp: System Access Requests":"Access","IT Supp: System Admins":"L3","IT Supp: ShareFile - CPQ":"L3","IT Supp: Quote to Invoice":"L3","IT Supp: Lead to Opp":"L3","IT Supp: Mulesoft Product Support":"L3","IT Supp: MuleSoft Product Support":"L3","IT Supp: EA Shared Services":"L3","IT Supp: CS/TS":"L3"}
def val(v):
    return str(v.get("value") or "") if isinstance(v,dict) else str(v or "")
def dt(v):
    return pd.to_datetime(val(v),errors="coerce")
def api(table,query,fields,limit):
    headers={"Accept":"application/json"}; auth=None
    if st.secrets.get("SN_API_KEY",""):
        headers["x-sn-apikey"]=st.secrets["SN_API_KEY"]
    elif st.secrets.get("SN_USERNAME","") and st.secrets.get("SN_PASSWORD",""):
        auth=(st.secrets["SN_USERNAME"],st.secrets["SN_PASSWORD"])
    else: raise RuntimeError("Configure ServiceNow credentials in Streamlit Secrets")
    rows=[]
    for offset in range(0,limit,200):
        size=min(200,limit-offset)
        r=requests.get(f"{BASE}/api/now/table/{table}",headers=headers,auth=auth,params={"sysparm_query":query,"sysparm_fields":fields,"sysparm_limit":size,"sysparm_offset":offset,"sysparm_display_value":"false"},timeout=45)
        r.raise_for_status(); batch=r.json().get("result",[]); rows.extend(batch)
        if len(batch)<size: break
    return rows
@st.cache_data(ttl=1800)
def group_names():
    rows=api("sys_user_group","nameIN"+",".join(GROUPS),"sys_id,name",200)
    return {val(x["sys_id"]):val(x["name"]) for x in rows}
@st.cache_data(ttl=900)
def tickets(scope,days,cap):
    q="assignment_group.nameIN"+",".join(GROUPS)
    if scope=="Open": q="active=true^"+q
    else:
        cutoff=(pd.Timestamp.now()-pd.Timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        q="active=false^sys_updated_on>="+cutoff+"^"+q
    return api("task",q+"^ORDERBYDESCsys_updated_on","sys_id,number,sys_created_on,closed_at,active,assignment_group",cap)
@st.cache_data(ttl=1800)
def audit(key):
    return api("sys_audit","documentkey="+key+"^fieldname=assignment_group^ORDERBYsys_created_on","sys_created_on,oldvalue,newvalue",2000)
def business_days(a,b):
    if pd.isna(a) or pd.isna(b) or b<=a: return 0.0
    day=a.normalize(); hours=0.0
    while day<b:
        nxt=day+pd.Timedelta(days=1)
        if day.weekday()<5: hours+=max(0,(min(b,nxt)-max(a,day)).total_seconds())/3600
        day=nxt
    return hours/24

def analyze(ticket,names,now):
    number=val(ticket.get("number")); created=dt(ticket.get("sys_created_on"))
    active=val(ticket.get("active")).lower()=="true"
    end=now if active else dt(ticket.get("closed_at"))
    current=names.get(val(ticket.get("assignment_group")),val(ticket.get("assignment_group")))
    level=GROUPS.get(current,"Other")
    result={"Ticket":number,"Opened On":created,"L1 Received":pd.NaT,"L1 Days":None,"L2 Received":pd.NaT,"L2 Days":None,"L3 Received":pd.NaT,"L3 Days":None,"Current Team":current,"Current Team Days":None,"Status":"Open" if active else "Closed","History Quality":"Not available"}
    if pd.isna(created) or pd.isna(end) or end<created:
        result["History Quality"]="Missing created/closed date";return result,[]
    changes=audit(val(ticket.get("sys_id")))
    if len(changes)>=2000:
        result["History Quality"]="Audit limit reached";return result,[]
    events=[]
    for c in changes:
        when=dt(c.get("sys_created_on"))
        if pd.isna(when) or not(created<=when<=end): continue
        old=names.get(val(c.get("oldvalue")),val(c.get("oldvalue")))
        new=names.get(val(c.get("newvalue")),val(c.get("newvalue")))
        events.append((when,old,new))
    events.sort(key=lambda x:x[0])
    if not events or not events[0][1]:
        result["History Quality"]="Initial assignment history missing";return result,[]
    start=created; group=events[0][1]; segments=[]; consistent=True
    for when,old,new in events:
        if old!=group or not new: consistent=False
        segments.append((start,when,group));start=when;group=new
    segments.append((start,end,group))
    if group!=current: consistent=False
    if not consistent:
        result["History Quality"]="Audit continuity mismatch";return result,[]
    totals={"L1":0.0,"L2":0.0,"L3":0.0}; timeline=[]
    for a,b,g in segments:
        lvl=GROUPS.get(g,"Other"); days=business_days(a,b)
        if lvl in totals:
            totals[lvl]+=days
            result[lvl+" Received"]=a  # Most recent receipt; repeated periods are in timeline
        timeline.append({"Ticket":number,"Received":a,"Transferred / End":b,"Assignment Group":g,"Level":lvl,"Business Days":round(days,2)})
    for lvl in totals: result[lvl+" Days"]=round(totals[lvl],2)
    result["Current Team Days"]=round(business_days(segments[-1][0],end),2)
    result["History Quality"]="Reconstructed (review completeness)"
    return result,timeline

with st.sidebar:
    scope=st.selectbox("Ticket population",["Open","Closed"])
    days=st.selectbox("Closed tickets updated within last",[30,90,180,365],index=1)
    cap=st.selectbox("Maximum tickets",[200,500,1000,2000],index=1)
    if st.button("Refresh API cache"): st.cache_data.clear();st.rerun()
st.info("Open tickets are shown by default without an update-date cutoff, up to the selected limit. Tickets outside the listed current groups are not included. Unverified dates and durations remain blank, not zero.")
try:
    with st.spinner("Loading ServiceNow tickets..."):
        rows=tickets(scope,days,cap); names=group_names()
    if not rows: st.warning("No tickets returned.");st.stop()
    summaries=[]; details=[]; failures=[]; now=pd.Timestamp.now();progress=st.progress(0)
    for i,t in enumerate(rows):
        try:
            item,events=analyze(t,names,now);summaries.append(item);details.extend(events)
        except Exception as e: failures.append(f"{val(t.get('number'))}: {type(e).__name__}: {e}")
        progress.progress((i+1)/len(rows))
    progress.empty()
    df=pd.DataFrame(summaries); hist=pd.DataFrame(details)
    if df.empty: st.error("No tickets analyzed. "+(failures[0] if failures else ""));st.stop()
    good=df["History Quality"].str.startswith("Reconstructed")
    c1,c2,c3=st.columns(3)
    c1.metric("Tickets loaded",len(rows));c2.metric("History reconstructed",int(good.sum()));c3.metric("Open tickets",int((df["Status"]=="Open").sum()))
    if len(rows)>=cap: st.warning("Ticket limit reached. Increase the limit for broader coverage.")
    if failures: st.warning(f"{len(failures)} ticket(s) failed to analyze. Example: {failures[0]}")
    search=st.text_input("Optional ticket number filter").strip().upper()
    view=df[df["Ticket"].str.contains(search,regex=False)] if search else df
    st.subheader("Simple ticket ownership report")
    cols=["Ticket","Opened On","L1 Received","L1 Days","L2 Received","L2 Days","L3 Received","L3 Days","Current Team","Current Team Days","Status","History Quality"]
    st.dataframe(view[cols],use_container_width=True,hide_index=True)
    st.caption("L1/L2/L3 Days are total days held at that level, including repeat visits. Received shows the latest entry. All figures exclude weekends. Blank means unverified.")
    with st.expander("View detailed transfer history"):
        if not hist.empty: st.dataframe(hist[hist["Ticket"].isin(view["Ticket"])],use_container_width=True,hide_index=True)
    st.download_button("Download simple report (CSV)",view[cols].to_csv(index=False).encode("utf-8-sig"),"EAST_Ownership_Simple.csv","text/csv")
    if not hist.empty: st.download_button("Download transfer history (CSV)",hist[hist["Ticket"].isin(view["Ticket"])].to_csv(index=False).encode("utf-8-sig"),"EAST_Ownership_Transfers.csv","text/csv")
    try:
        import openpyxl
        buf=io.BytesIO()
        with pd.ExcelWriter(buf,engine="openpyxl") as w:
            view[cols].to_excel(w,index=False,sheet_name="Simple Report")
            (hist[hist["Ticket"].isin(view["Ticket"])] if not hist.empty else pd.DataFrame({"Note":["No verified transfer history"]})).to_excel(w,index=False,sheet_name="Transfer History")
        st.download_button("Download Excel",buf.getvalue(),"EAST_Ownership_Simple.xlsx","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    except ImportError:
        st.caption("Excel download needs openpyxl in requirements.txt; CSV downloads work now.")
except Exception as e:
    st.error(f"ServiceNow data load failed: {type(e).__name__}: {e}")
