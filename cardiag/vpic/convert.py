"""Turn NHTSA's vPIC "standalone" PostgreSQL dump into one SQLite file.

This is a tool for whoever prepares the computer, not part of the window.
NHTSA publishes the database at https://vpic.nhtsa.dot.gov/downloads/ as
`vPICList_lite_<year>_<month>.plain.zip`. Unzip it, then run (from the
project folder):

    py -3.12-32 -m cardiag.vpic.convert vPICList_lite_2026_11.sql

The result is written to %APPDATA%\\CarDiag\\vpic.sqlite (or the path given
with --out). The dump is plain text: this script only reads the `COPY ...
FROM stdin` data blocks and the element-to-lookup table list of the
`felementattributevalue` function. Nothing in the file is run.

Only the tables the decoder needs are kept. The biggest table of the dump,
`wmiyearvalidchars`, is left out: it is a cache, and the decoder works out
the same characters from the patterns.
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from . import default_db_path

SCHEMA_VERSION = "1"

# table -> (columns kept, SQLite type of each). Order matters for INSERT.
TABLES: dict[str, list[tuple[str, str]]] = {
    "element": [("id", "INTEGER PRIMARY KEY"), ("name", "TEXT"),
                ("code", "TEXT"), ("lookuptable", "TEXT"),
                ("isprivate", "INTEGER"), ("groupname", "TEXT"),
                ("datatype", "TEXT"), ("decode", "TEXT"),
                ("weight", "INTEGER")],
    "wmi": [("id", "INTEGER PRIMARY KEY"), ("wmi", "TEXT"),
            ("manufacturerid", "INTEGER"), ("makeid", "INTEGER"),
            ("vehicletypeid", "INTEGER"), ("createdon", "TEXT"),
            ("updatedon", "TEXT"), ("countryid", "INTEGER"),
            ("publicavailabilitydate", "TEXT"), ("trucktypeid", "INTEGER")],
    "wmi_make": [("wmiid", "INTEGER"), ("makeid", "INTEGER")],
    "wmi_vinschema": [("id", "INTEGER PRIMARY KEY"), ("wmiid", "INTEGER"),
                      ("vinschemaid", "INTEGER"), ("yearfrom", "INTEGER"),
                      ("yearto", "INTEGER")],
    "vinschema": [("id", "INTEGER PRIMARY KEY"), ("tobeqced", "INTEGER")],
    "pattern": [("id", "INTEGER PRIMARY KEY"), ("vinschemaid", "INTEGER"),
                ("keys", "TEXT"), ("elementid", "INTEGER"),
                ("attributeid", "TEXT"), ("createdon", "TEXT"),
                ("updatedon", "TEXT")],
    "enginemodel": [("id", "INTEGER PRIMARY KEY"), ("name", "TEXT")],
    "enginemodelpattern": [("id", "INTEGER PRIMARY KEY"),
                           ("enginemodelid", "INTEGER"),
                           ("elementid", "INTEGER"), ("attributeid", "TEXT"),
                           ("createdon", "TEXT"), ("updatedon", "TEXT")],
    "make_model": [("id", "INTEGER PRIMARY KEY"), ("makeid", "INTEGER"),
                   ("modelid", "INTEGER")],
    "conversion": [("id", "INTEGER PRIMARY KEY"),
                   ("fromelementid", "INTEGER"), ("toelementid", "INTEGER"),
                   ("formula", "TEXT")],
    "defaultvalue": [("id", "INTEGER PRIMARY KEY"), ("elementid", "INTEGER"),
                     ("vehicletypeid", "INTEGER"), ("defaultvalue", "TEXT"),
                     ("createdon", "TEXT"), ("updatedon", "TEXT")],
    "vehiclespecschema": [("id", "INTEGER PRIMARY KEY"), ("makeid", "INTEGER"),
                          ("vehicletypeid", "INTEGER"),
                          ("tobeqced", "INTEGER")],
    "vehiclespecschema_model": [("id", "INTEGER PRIMARY KEY"),
                                ("vehiclespecschemaid", "INTEGER"),
                                ("modelid", "INTEGER")],
    "vehiclespecschema_year": [("id", "INTEGER PRIMARY KEY"),
                               ("vehiclespecschemaid", "INTEGER"),
                               ("year", "INTEGER")],
    "vspecschemapattern": [("id", "INTEGER PRIMARY KEY"),
                           ("schemaid", "INTEGER")],
    "vehiclespecpattern": [("id", "INTEGER PRIMARY KEY"),
                           ("vspecschemapatternid", "INTEGER"),
                           ("iskey", "INTEGER"), ("elementid", "INTEGER"),
                           ("attributeid", "TEXT"), ("createdon", "TEXT"),
                           ("updatedon", "TEXT")],
    "vindescriptor": [("id", "INTEGER PRIMARY KEY"), ("descriptor", "TEXT"),
                      ("modelyear", "INTEGER")],
    "vinexception": [("id", "INTEGER PRIMARY KEY"), ("vin", "TEXT"),
                     ("checkdigit", "INTEGER")],
    "errorcode": [("id", "INTEGER PRIMARY KEY"), ("name", "TEXT"),
                  ("additionalerrortext", "TEXT"), ("weight", "INTEGER")],
}

INDEXES = [
    "CREATE INDEX ix_wmi_wmi ON wmi (wmi)",
    "CREATE INDEX ix_wmi_make ON wmi_make (wmiid)",
    "CREATE INDEX ix_wvs_wmi ON wmi_vinschema (wmiid)",
    "CREATE INDEX ix_pattern_schema ON pattern (vinschemaid)",
    "CREATE INDEX ix_emp_model ON enginemodelpattern (enginemodelid)",
    "CREATE INDEX ix_enginemodel_name ON enginemodel (name)",
    "CREATE INDEX ix_make_model_model ON make_model (modelid)",
    "CREATE INDEX ix_vss_make ON vehiclespecschema (makeid)",
    "CREATE INDEX ix_vssm_schema ON vehiclespecschema_model "
    "(vehiclespecschemaid)",
    "CREATE INDEX ix_vssy_schema ON vehiclespecschema_year "
    "(vehiclespecschemaid)",
    "CREATE INDEX ix_vssp_schema ON vspecschemapattern (schemaid)",
    "CREATE INDEX ix_vsp_pattern ON vehiclespecpattern "
    "(vspecschemapatternid)",
    "CREATE INDEX ix_vindescriptor ON vindescriptor (descriptor)",
    "CREATE INDEX ix_vinexception ON vinexception (vin)",
    "CREATE INDEX ix_default_type ON defaultvalue (vehicletypeid)",
]

BOOL_COLUMNS = {"isprivate", "tobeqced", "iskey", "checkdigit"}

COPY_RE = re.compile(r"^COPY vpic\.(\w+) \((.*)\) FROM stdin;\s*$")
FUNC_START = "CREATE FUNCTION vpic.felementattributevalue("
WHEN_RE = re.compile(r"WHEN\s+(\d+)\s+THEN", re.I)
FROM_RE = re.compile(r"from\s+vpic\.(\w+)\s+where", re.I)

_ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f",
            "v": "\v", "\\": "\\"}


def unescape(field: str) -> str | None:
    """One field of a COPY text row: \\N is NULL, backslash escapes."""
    if field == r"\N":
        return None
    if "\\" not in field:
        return field
    out, i = [], 0
    while i < len(field):
        c = field[i]
        if c == "\\" and i + 1 < len(field):
            nxt = field[i + 1]
            out.append(_ESCAPES.get(nxt, nxt))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _value(column: str, raw: str | None):
    if raw is None:
        return None
    if column in BOOL_COLUMNS:
        return 1 if raw in ("t", "true", "1") else 0
    return raw


def create_schema(db: sqlite3.Connection) -> None:
    for table, cols in TABLES.items():
        db.execute("CREATE TABLE %s (%s)" % (
            table, ", ".join("%s %s" % c for c in cols)))
    # every id -> name lookup table of the dump, in one table
    db.execute("CREATE TABLE lookup (tbl TEXT, id TEXT, name TEXT, "
               "PRIMARY KEY (tbl, id))")
    db.execute("CREATE TABLE element_lookup (elementid INTEGER PRIMARY KEY, "
               "tbl TEXT)")
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")


def convert(sql_path, out_path, progress=None) -> dict:
    """Read the dump at sql_path, write the SQLite file at out_path (which is
    replaced only once the new file is complete). Returns row counts."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".part")
    if tmp.exists():
        tmp.unlink()
    db = sqlite3.connect(str(tmp))
    db.execute("PRAGMA journal_mode=OFF")
    db.execute("PRAGMA synchronous=OFF")
    create_schema(db)
    counts: dict[str, int] = {}
    element_lookup: dict[int, str] = {}
    try:
        with open(sql_path, encoding="utf-8", newline="\n") as f:
            in_func = False
            pending_when = None
            for line in f:
                if in_func:
                    if line.startswith("$$;"):
                        in_func = False
                        continue
                    m = WHEN_RE.search(line)
                    if m:
                        pending_when = int(m.group(1))
                    m = FROM_RE.search(line)
                    if m and pending_when is not None:
                        element_lookup[pending_when] = m.group(1).lower()
                        pending_when = None
                    continue
                if line.startswith(FUNC_START):
                    in_func = True
                    continue
                m = COPY_RE.match(line)
                if not m:
                    continue
                table = m.group(1).lower()
                cols = [c.strip().strip('"').lower()
                        for c in m.group(2).split(",")]
                counts[table] = _copy_block(db, f, table, cols)
                if progress:
                    progress(table, counts[table])
        db.executemany("INSERT INTO element_lookup VALUES (?, ?)",
                       sorted(element_lookup.items()))
        for stmt in INDEXES:
            db.execute(stmt)
        db.executemany("INSERT INTO meta VALUES (?, ?)", [
            ("schema", SCHEMA_VERSION),
            ("source_file", os.path.basename(str(sql_path))),
            ("built", datetime.now().strftime("%Y-%m-%d %H:%M")),
            ("license", "NHTSA vPIC, US Government work, public domain"),
        ])
        db.commit()
        db.execute("VACUUM")
    finally:
        db.close()
    missing = [t for t in TABLES if t not in counts]
    if missing or not element_lookup:
        tmp.unlink()
        raise ValueError("not a vPIC dump, missing: %s"
                         % ", ".join(missing or ["felementattributevalue"]))
    os.replace(tmp, out_path)
    return counts


def _copy_block(db, f, table, cols) -> int:
    keep = TABLES.get(table)
    rows, n = [], 0
    if keep is not None:
        names = [c for c, _ in keep]
        idx = [cols.index(c) for c in names]
        sql = "INSERT INTO %s VALUES (%s)" % (table, ",".join("?" * len(names)))
    elif cols[:2] == ["id", "name"]:
        names, idx = None, None
        sql = "INSERT OR REPLACE INTO lookup VALUES (?, ?, ?)"
    else:
        sql = None
    for line in f:
        if line.startswith("\\."):
            break
        n += 1
        if sql is None:
            continue
        fields = line.rstrip("\n").split("\t")
        if names is None:
            rows.append((table, unescape(fields[0]), unescape(fields[1])))
        else:
            rows.append(tuple(_value(c, unescape(fields[i]))
                              for c, i in zip(names, idx)))
        if len(rows) >= 50000:
            db.executemany(sql, rows)
            rows.clear()
    if rows:
        db.executemany(sql, rows)
    return n


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="py -3.12-32 -m cardiag.vpic.convert",
        description="Build CarDiag's offline VIN database from the NHTSA "
                    "vPIC PostgreSQL dump (.sql).")
    p.add_argument("sql", help="the unzipped vPICList_lite_*.sql file")
    p.add_argument("--out", default=None,
                   help="SQLite file to write (default: %s)"
                   % default_db_path())
    args = p.parse_args(argv)
    out = Path(args.out) if args.out else default_db_path()
    print("Reading %s ..." % args.sql)
    counts = convert(args.sql, out,
                     progress=lambda t, n: print("  %-34s %9d rows" % (t, n)))
    print("Done: %s (%d tables, %.0f MB)" % (
        out, len(counts), out.stat().st_size / 1e6))
    return 0


if __name__ == "__main__":
    sys.exit(main())
