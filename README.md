# AV & MDM Asset Compliance Dashboard

A Streamlit app that reads Excel asset lists and shows which devices are missing Antivirus (AV) or Mobile Device Management (MDM). It also has a chat assistant for questions about the data.

## Features

- Total assets, devices without AV, devices without MDM, fully compliant devices and devices missing both
- Compliant and non-compliant percentages for AV and MDM
- **Ask AI:** ask questions such as "who is missing AV?" and download result tables as Excel
- **Overview:** compliance charts and summary table
- **Devices:** filter, search and download an Excel report
- **Data quality:** duplicate and blank serial numbers, and devices not in the inventory

## How it works

1. You upload the inventory, AV list and MDM list.
2. Python matches devices by serial number (ignoring case and extra spaces).
3. A device is marked "Installed" for AV or MDM if its serial number appears in that list.
4. Python calculates the dashboard numbers.
5. In the chat, the LLM (`openai/gpt-oss-20b` on Groq) chooses a lookup, Python runs it, and the LLM writes the reply. Some replies, such as name suggestions, come directly from Python.

## Input files

All files must be `.xlsx`.

| File | Required | Needs |
| --- | --- | --- |
| Inventory | Yes | Serial number column; user name column is optional |
| AV list | For AV results | Serial number column |
| MDM list | For MDM results | Serial number column |

Include only devices that have AV in the AV list, and only enrolled devices in the MDM list. The app does not read a status column from these files.

## Setup (Windows PowerShell)

Developed with Python 3.14.

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

## Run

For the chat, create a file named `.env` next to `app.py` with this line (it is listed in `.gitignore`):

```
GROQ_API_KEY=your-key
```

```powershell
python make_dummy.py          # creates dummy Excel files (overwrites files with the same names)
streamlit run app.py
```

Upload `inventory.xlsx`, `av.xlsx` and `mdm.xlsx` in the matching sidebar slots.

## Data and security

- Use dummy data unless your company has approved sending real data to Groq.
- The chat sends Groq the column names, your question, up to three earlier question-and-answer pairs, and the results of lookups. These can include names, serial numbers, AV/MDM status, department, employee ID, asset type and grouped counts.
- Never commit API keys, Excel files or reports.
- The app has no login or access control. Do not deploy it publicly.

## Limitations

- Chat answers can be wrong. Check them against the **Devices** tab.
- The wrong-slot warning relies on file names and identical files, so it can miss mistakes.
- All inventory devices are counted for both AV and MDM, whatever their asset type.
