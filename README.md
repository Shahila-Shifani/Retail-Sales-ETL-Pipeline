# Retail Sales ETL Pipeline (Python, Pandas, MySQL)

This project takes raw retail data from CSV files, cleans it, checks for errors, and loads the valid records into MySQL.

It also saves rejected records with reasons, so it's easy to see what went wrong instead of silently losing data.

## What I used
- Python
- Pandas
- MySQL
- SQLAlchemy
- Pytest

## What it does
- Reads customer, product, order, and order detail CSV files.
- Cleans and standardises messy data.
- Checks missing values, duplicates, invalid dates, and other errors.
- Saves clean and rejected records separately.
- Loads valid data into MySQL.
- Generates reports and logs for each run.

## Project Structure

```text
retail-sales-etl-pipeline/
├── config/
├── data/
│   ├── raw/
│   ├── processed/
│   └── rejected/
├── logs/
├── reports/
├── scripts/
├── src/
└── tests/
```

## How to Run

Install the required packages:

```bash
pip install -r requirements.txt
```

Generate sample data:

```bash
python scripts/generate_raw_data.py
```

Run the pipeline without loading into MySQL:

```bash
python -m src.pipeline --dry-run
```

Run the tests:

```bash
python -m pytest
```

For MySQL loading, configure your database credentials in `.env` and follow the setup instructions in the project documentation.

## Testing

The project includes **166 automated tests**, covering data extraction, cleaning, validation, database loading, and pipeline execution.

It was tested with Python 3.12 and MySQL 8.0.46.

## Future Improvements
- Add incremental data loading.
- Connect the pipeline to Power BI.
- Handle larger datasets.
- Add automated scheduling.

**Note:** All sample retail data is generated for this project.