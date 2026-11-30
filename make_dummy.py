import pandas as pd

files = {"inventory": [1, 2, 3, 4], "av": [1, 3], "mdm": [1, 2]}

for name, ids in files.items():
    serials = [f"SN-{i:03}" for i in ids]
    pd.DataFrame({"Serial Number": serials}).to_excel(f"{name}.xlsx", index=False)

print("Created inventory.xlsx, av.xlsx and mdm.xlsx")
pd.DataFrame({
    "Serial Number": ["SN-001", "SN-002", "SN-003", "SN-004"],
    "User Name": ["Arun", "Suba", "Priya", "Karthik"],
}).to_excel("inventory.xlsx", index=False)