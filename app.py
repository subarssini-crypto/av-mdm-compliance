import json
import os
import re
from io import BytesIO
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st
from groq import Groq

MODEL = "openai/gpt-oss-20b"
NONE = "(none)"
AV_COL, MDM_COL = "AV Status", "MDM Status"


def load_key(path):
    """Read GROQ_API_KEY from a .env file, if there is one."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, _, value = line.partition("=")
        value = value.strip().strip("\"'")
        if name.strip() == "GROQ_API_KEY" and value:
            os.environ["GROQ_API_KEY"] = value


load_key(Path(__file__).with_name(".env"))

st.set_page_config(page_title="AV & MDM Compliance", layout="wide")
st.title("AV & MDM Compliance Dashboard")


# ---------- Load files ----------
def guess(columns, words, default=0):
    for i, col in enumerate(columns):
        if any(w in col.lower() for w in words):
            return i
    return default


uploads = {}  # slot -> (file name, file contents)


def load(label):
    file = st.file_uploader(label, type="xlsx", key=label)
    if not file:
        return None, None
    uploads[label] = (getattr(file, "name", ""), file.getvalue())
    df = pd.read_excel(file, dtype=str).fillna("")
    columns = list(df.columns)
    col = st.selectbox(f"Serial number column ({label})", columns,
                       index=guess(columns, ["serial", "s/n"]), key=f"serial_{label}")
    return df, col


def clean(series):
    return series.astype(str).str.strip().str.upper()


with st.sidebar:
    st.header("Upload files")
    inv_raw, inv_serial = load("Inventory")
    av_raw, av_serial = load("AV list")
    mdm_raw, mdm_serial = load("MDM list")
    user_col = NONE
    if inv_raw is not None:
        options = [NONE] + list(inv_raw.columns)
        user_col = st.selectbox("User name column (Inventory)", options,
                                index=guess(options, ["user", "assigned", "employee"]))

if inv_raw is None:
    st.info("Upload the inventory file in the sidebar to begin.")
    st.stop()

HINTS = {"Inventory": {"inventory"}, "AV list": {"av", "antivirus"}, "MDM list": {"mdm"}}
problems = []
for slot, (filename, content) in uploads.items():
    words = set(re.findall(r"[a-z]+", filename.lower()))
    looks_like = [other for other, hints in HINTS.items() if words & hints]
    if looks_like and slot not in looks_like:
        problems.append(f"'{filename}' is in the {slot} slot but its name suggests "
                        f"{' or '.join(looks_like)}.")
slots = list(uploads)
for i, first in enumerate(slots):
    for second in slots[i + 1:]:
        if uploads[first][1] == uploads[second][1]:
            problems.append(f"The same file is in both {first} and {second}.")
if problems:
    st.error("Check your uploads. " + " ".join(problems))
    if not st.checkbox("I have checked: every file is in the correct slot"):
        st.stop()

serials = clean(inv_raw[inv_serial])
blank_count = int((serials == "").sum())
duplicate_count = int(serials[serials != ""].duplicated().sum())

devices = inv_raw.copy()
devices[inv_serial] = serials
devices = devices[devices[inv_serial] != ""].drop_duplicates(subset=inv_serial)
total = len(devices)
if total == 0:
    st.error("No serial numbers found. Check the selected column.")
    st.stop()

inventory = set(devices[inv_serial])
tools_found = {
    "AV": None if av_raw is None else set(clean(av_raw[av_serial])) - {""},
    "MDM": None if mdm_raw is None else set(clean(mdm_raw[mdm_serial])) - {""},
}

for control, column in [("AV", AV_COL), ("MDM", MDM_COL)]:
    found = tools_found[control]
    if found is None:
        devices[column] = "Not uploaded"
    else:
        devices[column] = devices[inv_serial].map(
            lambda s: "Installed" if s in found else "Missing")

summary, unknown = [], {}
for control, found in tools_found.items():
    if found is None:
        continue
    missing = len(inventory - found)
    summary.append({
        "Control": control, "Not installed": missing, "Total": total,
        "Compliant %": round(100 * (total - missing) / total, 1),
        "Non-compliant %": round(100 * missing / total, 1),
    })
    unknown[control] = sorted(found - inventory)

both_uploaded = all(v is not None for v in tools_found.values())
fully = int(((devices[AV_COL] == "Installed") & (devices[MDM_COL] == "Installed")).sum())
neither = int(((devices[AV_COL] == "Missing") & (devices[MDM_COL] == "Missing")).sum())

for control, items in unknown.items():
    found = tools_found[control]
    if found and len(items) > len(found) / 2:
        st.warning(f"Most devices in the {control} list are not in the inventory. "
                   "Check the files and the selected serial number columns.")

# ---------- Headline numbers ----------
cards = st.columns(5)
cards[0].metric("Total assets", total, border=True)
for card, control in zip(cards[1:3], ["AV", "MDM"]):
    row = next((r for r in summary if r["Control"] == control), None)
    if row:
        card.metric(f"Without {control}", f"{row['Not installed']} / {total}", border=True)
        card.caption(f"{row['Compliant %']}% compliant, "
                     f"{row['Non-compliant %']}% non-compliant")
    else:
        card.metric(f"Without {control}", "Pending", border=True)
cards[3].metric("Fully compliant", f"{fully} / {total}" if both_uploaded else "Pending",
                border=True)
cards[4].metric("Missing both", f"{neither} / {total}" if both_uploaded else "Pending",
                border=True)


# ---------- Tools the LLM can call ----------
def query_devices(filters=None, match="all", group_by=None, tables=None):
    filters = filters or []
    masks = []
    for f in filters:
        column = f.get("column")
        op = f.get("op") or f.get("operator") or "equals"
        value = str(f.get("value", "")).strip().lower()
        if column not in devices.columns:
            return {"error": f"No column called {column}"}
        if column in (AV_COL, MDM_COL) and (devices[column] == "Not uploaded").all():
            return {"error": f"{column}: file not uploaded, so this is unknown"}
        text = devices[column].astype(str).str.strip().str.lower()
        if column == user_col and op != "not_equals" and value:
            masks.append(text.str.contains(rf"(?<![a-z]){re.escape(value)}(?![a-z])"))
        elif op == "contains":
            masks.append(text.str.contains(value, regex=False))
        elif op == "not_equals":
            masks.append(text != value)
        else:
            masks.append(text == value)

    result = devices
    if masks:
        combined = masks[0]
        for mask in masks[1:]:
            combined = (combined | mask) if match == "any" else (combined & mask)
        result = devices[combined]

    count = len(result)
    answer = {"matching_devices": count, "total_assets": total,
              "percent_of_all_assets": round(100 * count / total, 1)}

    if count == 0:
        answer["note"] = ("Nothing matched. If this was a search for a person or device, "
                          "it is not in the inventory, so its status is unknown.")
        return answer

    if group_by:
        if group_by not in devices.columns:
            return {"error": f"No column called {group_by}"}
        counts = result[group_by].replace("", "(blank)").value_counts().head(50)
        answer["groups"] = {
            str(k): {"count": int(v), "percent_of_matching": round(100 * v / count, 1)}
            for k, v in counts.items()}
        return answer

    # Skip a table whose devices are all in one already shown
    if tables is not None and not any(
            set(result[inv_serial]) <= set(t[inv_serial]) for t in tables):
        tables.append(result)

    # Rows go to the LLM only when someone asks about a specific person or device
    specific = any(f.get("column") in (user_col, inv_serial) for f in filters)
    if specific and count <= 5:
        wanted = [c for c in [user_col, inv_serial, AV_COL, MDM_COL] if c in result.columns]
        answer["rows"] = result[wanted].to_dict("records")
    else:
        answer["note"] = ("Success. The full table is now displayed to the user. "
                          f"Reply with one sentence saying the table below shows {count} "
                          "devices. Do not repeat the rows and do not refuse.")
    return answer


def get_summary():
    return {
        "total_assets": total,
        "controls": summary or "No AV or MDM file uploaded",
        "fully_compliant": fully if both_uploaded else "unknown",
        "missing_both": neither if both_uploaded else "unknown",
        "in_tool_list_but_not_inventory": {k: len(v) for k, v in unknown.items()},
        "duplicate_serials_removed": duplicate_count,
        "blank_serials_removed": blank_count,
    }


COLUMNS = list(devices.columns)
TOOLS = [
    {"type": "function", "function": {
        "name": "get_summary",
        "description": "Overall counts, compliance percentages and data quality",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "query_devices",
        "description": "Search, filter, count or group the inventory devices",
        "parameters": {"type": "object", "properties": {
            "filters": {"type": ["array", "null"], "items": {
                "type": "object", "properties": {
                    "column": {"type": "string", "description": f"One of {COLUMNS}"},
                    "op": {"type": "string",
                           "description": "equals, contains or not_equals"},
                    "value": {"type": "string"},
                }}},
            "match": {"type": ["string", "null"], "description": "all or any"},
            "group_by": {"type": ["string", "null"],
                         "description": "Column name to group by, or null"},
        }},
    }},
]

SYSTEM = f"""You are an IT asset compliance assistant.
Columns: {COLUMNS}. Person name column: {user_col}. Serial column: {inv_serial}.
{AV_COL} and {MDM_COL} are Installed, Missing or Not uploaded.

About this dashboard (answer questions about it from these facts, without tools):
- You are this dashboard's assistant, running the {MODEL} model through the Groq API.
  Your name is "Asset Assistant". Do not call yourself ChatGPT.
- Files go in three sidebar slots: Inventory, AV list and MDM list. Inventory is required.
- A file in the wrong slot gives wrong results. Swapping AV and MDM swaps their numbers.
  An inventory file in the AV or MDM slot shows false full compliance.
- The app warns when a file name suggests another slot or the same file is used twice.
  It cannot detect every mistake.
- Devices are matched by serial number. Statuses change only when new files are uploaded.

- Every table shown in the chat has an Excel download button, so you CAN provide Excel
  files. When asked for one, call query_devices with the right filters (none for all).
- Never type out CSV or table data in your reply, and never write example or invented
  names or serial numbers.

- You are read-only: you cannot add, edit, delete or upload records. Never offer to.
- If the user asks about names or serials from an earlier reply that are not in the
  files, say that the earlier reply was wrong and those entries are not real records.
  Never suggest adding them to the inventory.

Rules:
0. If a message is unclear, ask what the user means and do not call any tool.
1. Any fact or number about this organisation's assets must come from a tool call
   made for the current question. Never guess or calculate it yourself.
2. For a person, use query_devices with op "contains" on the person name column.
   If several records match, report each one separately with its serial number.
   The same name may be two people or one person with two devices, so do not
   assume which. Ask which one is meant.
3. If the data has no column that answers the question, say what is missing.
4. For how-to or general security questions (for example how to install AV or enrol
   in MDM), give short numbered steps. Start with "General guidance:" and say the
   company's IT procedure and approved product take priority. Do not invent the
   company's product names, links or policies. If a person is named, also look up
   their status first.
5. Answer the question that was asked, clearly and briefly. Showing names, serial
   numbers and statuses from the uploaded files is what this dashboard is for.
6. If the message is only a name, or does not say AV or MDM, report both.
7. Use names and serial numbers exactly as they appear in the records.
8. Never reuse facts from earlier replies. Use only records given for this question."""


def name_parts(full_name):
    return re.findall(r"[a-z]+", str(full_name).lower())


def find_people(question):
    """Find people whose name, or a whole part of it, is typed in the question."""
    if user_col == NONE:
        return []
    words = {w for w in re.findall(r"[a-z]+", question.lower()) if len(w) >= 3}

    def named(full_name):
        return any(p in words for p in name_parts(full_name))

    rows = devices[devices[user_col].map(named)]
    if len(rows) > 5:
        return []
    # Extra details help tell apart people who share a name
    extra = [c for c in devices.columns
             if any(w in c.lower() for w in ["department", "employee id", "asset type"])]
    return rows[[user_col, inv_serial, *extra, AV_COL, MDM_COL]].to_dict("records")


def suggest_names(question):
    """For a partly typed name with no exact match, list the closest names."""
    if user_col == NONE:
        return {}
    names = [n.strip() for n in devices[user_col].unique() if n.strip()]
    known = {p for n in names for p in name_parts(n)}
    suggestions = {}
    for word in re.findall(r"[a-z]+", question.lower()):
        if len(word) >= 4 and word not in known:
            close = [n for n in names
                     if any(p.startswith(word) for p in name_parts(n))]
            if close:
                suggestions[word] = close[:5]
    return suggestions


def serials_in(text):
    return {s for s in inventory
            if re.search(rf"(?<![A-Z0-9]){re.escape(s)}(?![A-Z0-9])", text.upper())}


def ask(history):
    suggestions = suggest_names(history[-1]["content"])
    if suggestions:
        text = " ".join(
            f"No exact match for '{word}'. Did you mean {' or '.join(names)}?"
            for word, names in suggestions.items())
        return (text + " Type the full name to see the status.", [],
                [{"tool": "name check (Python)", "result": suggestions}])

    client = Groq()
    messages = [{"role": "system", "content": SYSTEM}] + history
    tables, lookups = [], []
    records = find_people(history[-1]["content"])
    if records:
        messages.insert(-1, {"role": "system", "content":
                             "Verified records for the name typed: " + json.dumps(records)})
        tables.append(pd.DataFrame(records))
        lookups.append({"tool": "name match (Python)", "result": records})
    retried = False
    failures = 0
    for _ in range(6):
        try:
            reply = client.chat.completions.create(
                model=MODEL, messages=messages, tools=TOOLS, temperature=0
            ).choices[0].message
        except Exception as error:
            if "tool_use_failed" in str(error) and failures < 2:
                failures += 1
                messages.append({"role": "system", "content":
                                 "The tool request was invalid. Follow the tool schema."})
                continue
            if records:
                return ("The AI request failed. This record is from your files:",
                        tables, lookups)
            raise
        if not reply.tool_calls:
            text = reply.content or ""
            # Every serial number in the reply must come from this question's records
            allowed = serials_in(json.dumps(lookups))
            for table in tables:
                allowed |= set(table[inv_serial])
            invented = [t for t in re.findall(r"\b[A-Z]{2,4}-?\d{3,}\b", text.upper())
                        if t not in inventory and not t.startswith("ISO")]
            if serials_in(text) <= allowed and not invented:
                refused = re.search(r"\b(can.t|cannot|unable to|not able to)\s+"
                                    r"(provide|share|list|disclose|give)", text.lower())
                if tables and refused:
                    rows = sum(len(t) for t in tables)
                    text = f"The table below shows {rows} matching device(s)."
                asked = history[-1]["content"].lower()
                wants_file = (
                    re.search(r"\b(excel|xlsx|spreadsheet)\b", asked)
                    and re.search(r"\b(create|make|give|generate|export|download|get|send|need|want)\b"
                                  r"|\b(excel|xlsx|spreadsheet)( file| sheet)? (of|for|with)\b", asked)
                    and not re.search(r"\b(how|why|what if|slots?|upload\w*)\b", asked))
                if wants_file and not tables:
                    tables.append(devices)
                    text = (f"Here are all {total} devices. "
                            "Use the download button below the table.")
                elif wants_file:
                    text += " Use the download button below the table."
                return text, tables, lookups
            if not retried:
                retried = True
                messages.append({"role": "system", "content":
                                 "That reply used unverified data. Call a tool for the "
                                 "current question and answer only from its result."})
                continue
            return ("I couldn't verify that answer against your files. "
                    "Please ask again with the full name."), tables, lookups
        messages.append(reply)
        for call in reply.tool_calls:
            try:
                args = json.loads(call.function.arguments or "{}") or {}
                if call.function.name == "query_devices":
                    result = query_devices(args.get("filters"), args.get("match"),
                                           args.get("group_by"), tables)
                elif call.function.name == "get_summary":
                    result = get_summary()
                else:
                    result = {"error": "Unknown tool"}
            except (ValueError, TypeError, AttributeError) as error:
                args, result = {}, {"error": f"Bad tool request: {error}"}
            lookups.append({"tool": call.function.name, "input": args, "result": result})
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": json.dumps(result)})
    return None, tables, lookups


def to_excel(table):
    buffer = BytesIO()
    table.to_excel(buffer, index=False, engine="openpyxl")
    return buffer.getvalue()


def show(message):
    with st.chat_message(message["role"]):
        st.markdown(message["content"])
        for table in message.get("tables", []):
            st.dataframe(table, hide_index=True)
            st.download_button("Download this table (Excel)", to_excel(table),
                               "asset_list.xlsx", key=f"download_{id(table)}")
        if message["role"] == "assistant":
            with st.expander("What the lookup returned"):
                st.write(message.get("lookups")
                         or "No lookup was made, so this is not based on your data.")


# ---------- Page tabs: assistant first ----------
ask_tab, overview_tab, devices_tab, quality_tab = st.tabs(
    ["Ask AI", "Overview", "Devices", "Data quality"])

with ask_tab:
    st.caption("Ask about compliance, people or devices, or how to fix a gap. "
               "AI answers can be wrong, so check the lookup.")
    chat = st.session_state.setdefault("chat", [])
    if st.button("Clear chat"):
        chat.clear()
    box = st.container()
    question = st.chat_input("Example: who is missing AV?")
    with box:
        for message in chat:
            show(message)
        if question:
            chat.append({"role": "user", "content": question})
            show(chat[-1])
            if not os.environ.get("GROQ_API_KEY"):
                st.error("GROQ_API_KEY is not set. Add it to the .env file next to app.py.")
            else:
                answered = []
                for asked, replied in zip(chat, chat[1:]):
                    if asked["role"] == "user" and replied["role"] == "assistant":
                        answered += [asked, replied]
                history = [{"role": m["role"], "content": m["content"]}
                           for m in answered[-6:] + [chat[-1]]]
                try:
                    with st.spinner("Checking the data..."):
                        text, tables, lookups = ask(history)
                    chat.append({"role": "assistant", "tables": tables, "lookups": lookups,
                                 "content": text or "I couldn't get an answer. "
                                                    "Please rephrase the question."})
                    show(chat[-1])
                except Exception as error:  # network, key or rate limit problems
                    st.error(f"The AI request failed. Please try again. Details: {error}")

with overview_tab:
    if not summary:
        st.warning("Upload an AV or MDM list to see compliance.")
    for column, row in zip(st.columns(2), summary):
        fig = px.pie(
            names=["Compliant", "Non-compliant"],
            values=[row["Total"] - row["Not installed"], row["Not installed"]],
            hole=0.6, title=f"{row['Control']} compliance",
            color=["Compliant", "Non-compliant"],
            color_discrete_map={"Compliant": "#2e7d32", "Non-compliant": "#c62828"},
        )
        column.plotly_chart(fig, key=row["Control"])
    if summary:
        st.dataframe(pd.DataFrame(summary), hide_index=True)

with devices_tab:
    views = {
        "All devices": devices,
        "Missing AV": devices[devices[AV_COL] == "Missing"],
        "Missing MDM": devices[devices[MDM_COL] == "Missing"],
        "Missing both": devices[(devices[AV_COL] == "Missing")
                                & (devices[MDM_COL] == "Missing")],
    }
    view = views[st.selectbox("Show", list(views))]
    search = st.text_input("Search any column")
    if search:
        hit = view.astype(str).apply(
            lambda c: c.str.contains(search, case=False, regex=False)).any(axis=1)
        view = view[hit]
    st.caption(f"{len(view)} devices")
    st.dataframe(view, hide_index=True)

    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame(summary or [{"Total": total}]).to_excel(
            writer, sheet_name="Summary", index=False)
        devices.to_excel(writer, sheet_name="All devices", index=False)
        for name in ["Missing AV", "Missing MDM"]:
            views[name].to_excel(writer, sheet_name=name, index=False)
    st.download_button("Download Excel report", buffer.getvalue(), "compliance_report.xlsx")

with quality_tab:
    a, b = st.columns(2)
    a.metric("Duplicate serials removed", duplicate_count, border=True)
    b.metric("Blank serials removed", blank_count, border=True)
    for control, items in unknown.items():
        st.subheader(f"In the {control} list but not in inventory: {len(items)}")
        if items:
            st.dataframe(pd.DataFrame({"Serial number": items}), hide_index=True)
