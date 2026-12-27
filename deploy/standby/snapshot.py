import json
import time
from sqlalchemy import create_engine, select, text
from bankrotai.db import Base, get_engine

dst = create_engine("sqlite:////tmp/active.db", json_serializer=lambda x: json.dumps(x,ensure_ascii=False))
Base.metadata.create_all(dst)
with get_engine().connect().execution_options(isolation_level="REPEATABLE READ") as src, dst.begin() as out:
    src.execute(text("SET TRANSACTION READ ONLY"))
    out.exec_driver_sql("PRAGMA synchronous=OFF")
    out.exec_driver_sql("PRAGMA journal_mode=OFF")
    out.exec_driver_sql("CREATE TABLE alembic_version(version_num TEXT PRIMARY KEY)")
    out.exec_driver_sql("INSERT INTO alembic_version VALUES (?)",(src.scalar(text("SELECT version_num FROM alembic_version")),))
    out.exec_driver_sql("CREATE TABLE standby_metadata(created REAL)")
    out.exec_driver_sql("INSERT INTO standby_metadata VALUES (?)",(time.time(),))
    for name,condition in [
        ("app_users","is_active"), ("region_directory","true"),
        ("processed_lots","NOT is_archived"),
        ("canonical_lots","id IN (SELECT canonical_lot_id FROM source_lots WHERE is_active AND NOT is_archived)"),
        ("source_lots","is_active AND NOT is_archived"),
        ("map_datasets","is_current AND status='ready'"),
        ("map_tiles","dataset_id IN (SELECT id FROM map_datasets WHERE is_current)")]:
        table = Base.metadata.tables[name]
        columns = [c for c in table.c if c.name not in ("raw_data","deposit_payment_details","organizer_contact")]
        query = select(*columns).where(text(condition)).execution_options(yield_per=300)
        count = 0
        for batch in src.execute(query).mappings().partitions(300):
            out.execute(table.insert(), [dict(row) for row in batch])
            count += len(batch)
        print(name,count,flush=True)
        if not count and name!="region_directory":
            raise RuntimeError("Empty snapshot table: "+name)
    assert out.scalar(text("SELECT COUNT(*) FROM map_tiles")) == out.scalar(text("SELECT tile_count FROM map_datasets"))
    out.exec_driver_sql("ANALYZE")

