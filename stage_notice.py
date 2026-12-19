"""把一份规范化通知写入 Flask 数据库待审区，不访问网络。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from campuscomp import create_app
from campuscomp.db import connect_db, database_path
from campuscomp.services.normalized_ingestion import ingest_normalized_notice, load_notice_file


ROOT = Path(__file__).resolve().parent


def main() -> int:
    parser = argparse.ArgumentParser(description="写入 C 部分规范化待审通知")
    parser.add_argument("notice", nargs="?", type=Path, default=ROOT / "fixtures" / "c_part_pending_notice.json")
    args = parser.parse_args()
    app = create_app()
    connection = connect_db(database_path(app.config))
    try:
        result = ingest_normalized_notice(connection, load_notice_file(args.notice))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
