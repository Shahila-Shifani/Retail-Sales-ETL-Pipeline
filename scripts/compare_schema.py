"""Compare the table definitions of two MySQL databases.

    python scripts/compare_schema.py URL_A URL_B

Used to confirm that the database the ETL creates from config/schema.sql has the same
tables, columns, types, defaults, indexes, foreign keys and check constraints as the
Retail Sales Database project. Example URLs:
    mysql+pymysql://user:password@127.0.0.1:3306/retail_data_warehouse
Exit code 0 if identical, 1 if there are differences.
"""
import re
import sys

from sqlalchemy import create_engine, text

QUERIES = {
    "columns": """SELECT table_name, column_name, column_type, is_nullable, column_default, extra, column_key
                  FROM information_schema.columns WHERE table_schema = DATABASE() ORDER BY 1, ordinal_position""",
    "indexes": """SELECT table_name, index_name, non_unique, seq_in_index, column_name
                  FROM information_schema.statistics WHERE table_schema = DATABASE() ORDER BY 1, 2, 4""",
    "foreign keys": """SELECT rc.table_name, rc.constraint_name, rc.referenced_table_name, rc.delete_rule, rc.update_rule,
                              kcu.column_name, kcu.referenced_column_name
                       FROM information_schema.referential_constraints rc
                       JOIN information_schema.key_column_usage kcu
                         ON kcu.constraint_schema = rc.constraint_schema AND kcu.constraint_name = rc.constraint_name
                       WHERE rc.constraint_schema = DATABASE() ORDER BY 1, 2""",
    "check constraints": """SELECT tc.table_name, cc.constraint_name, cc.check_clause
                            FROM information_schema.check_constraints cc
                            JOIN information_schema.table_constraints tc
                              ON tc.constraint_schema = cc.constraint_schema AND tc.constraint_name = cc.constraint_name
                            WHERE cc.constraint_schema = DATABASE() ORDER BY 1, 2""",
}


def snapshot(url: str) -> dict[str, list[tuple]]:
    engine = create_engine(url)
    with engine.connect() as conn:
        return {name: [tuple(str(v) for v in row) for row in conn.execute(text(sql))] for name, sql in QUERIES.items()}


def main(url_a: str, url_b: str) -> int:
    a, b = snapshot(url_a), snapshot(url_b)
    differences = 0
    for name in QUERIES:
        only_a, only_b = sorted(set(a[name]) - set(b[name])), sorted(set(b[name]) - set(a[name]))
        print(f"{name}: {len(a[name])} vs {len(b[name])} entries -> {'identical' if not only_a and not only_b else 'DIFFERENT'}")
        for row in only_a:
            print("   only in A:", row)
        for row in only_b:
            print("   only in B:", row)
        differences += len(only_a) + len(only_b)
    return 0 if differences == 0 else 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
