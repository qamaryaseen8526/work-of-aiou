# WORK OF AIOU

A private, local Flask + SQLite student, case and payment management application.
This is an independent personal-use application, not an official AIOU or government website.

## 1. Requirements
- Windows 10/11
- Python 3.10 or newer
- VS Code (optional)

## 2. First-time setup (Windows PowerShell)
Open this project folder in VS Code, then run:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python app.py
```

If PowerShell blocks activation, run this once in the current terminal:
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

On first launch the application creates `.env`, generates an Admin password, and prints that password in the terminal. Save it safely. The password is also stored in the local `.env` file.

## 3. Configure Operator
1. Stop the application with Ctrl+C.
2. Open `.env` in VS Code.
3. Set `OPERATOR_CNIC` to the Operator's CNIC number.
4. Set `OPERATOR_PASSWORD` to a strong password.
5. Save the file and restart `python app.py`.

The application supports exactly two account roles: Admin and Operator. There is no registration or user-creation page. Operator is initialized only when the two Operator values are configured.

## 4. Open the website
Visit: http://127.0.0.1:5000

## 5. Excel
Admin can import `.xlsx` files. The importer recognizes the original student headers from Book1.xlsx and the separate payment header row (`NAME`, `AMOUNT`, `DATE`, `TIME`, `PURPOSE`) when present.
Exports create a workbook with separate `Students` and `Payments` sheets.

For legacy `.xls` files, first open the file in Excel and save it as `.xlsx`.

## 6. Data and privacy
- Database: `database/work_of_aiou.db`
- Backups: `backups/`
- Exports: `exports/`
- Imported files: `imports/`
- Keep `.env` private. Do not send it to anyone or upload it to public repositories.
- This app binds to `127.0.0.1` only and is intended for use on this computer.

## 7. Important
Make regular backups. Before importing a large workbook, keep a copy of the original file.
