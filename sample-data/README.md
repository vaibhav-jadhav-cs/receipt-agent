# Sample Data & Extraction Evaluation

Place up to any number of sample receipt images (`<name>.jpg`, `<name>.png`, or `<name>.pdf`) in this folder alongside a matching `<name>.expected.json` file.

Before running `scripts/eval_extraction.py`, **you must edit the `null` fields in each `.expected.json` file with the true values printed on your real bills**. Leaving a field as `null` skips checking that field.

Run manually from the repo root (incurs AWS Textract AnalyzeExpense charges — nothing is written to S3 or DynamoDB):

```powershell
.\.venv\Scripts\python.exe scripts\eval_extraction.py --confirm-cost
```
