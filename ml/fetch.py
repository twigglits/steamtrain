# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Fetch the public datasets the launch-option model trains on, into a local cache.

No scraping and no logins: every source here is a published, openly licensed dataset.
  - ProtonDB report dump (ODbL 1.0 + DbCL), monthly, from github.com/bdefore/protondb-data
  - AreWeAntiCheatYet games.json (anti-cheat per game), from github.com/AreWeAntiCheatYet
  - Wikidata (CC0): Steam app id -> game engine(s) and first publication year

Usage: uv run ml/fetch.py [--cache DIR] [--force]
"""
import argparse
import csv
import http.client
import io
import json
import os
import re
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

UA = {"User-Agent": "steamtrain-ml/0.1 (+https://github.com/twigglits/steamtrain)"}
PROTONDB_LIST = "https://api.github.com/repos/bdefore/protondb-data/contents/reports"
PROTONDB_RAW = "https://raw.githubusercontent.com/bdefore/protondb-data/master/reports/{name}"
AWACY_RAW = "https://raw.githubusercontent.com/AreWeAntiCheatYet/AreWeAntiCheatYet/master/games.json"
WIKIDATA = "https://query.wikidata.org/sparql"
# Two light queries rather than one joined one: the joined form times out server-side.
WIKIDATA_ENGINES = """
SELECT ?steam ?engineLabel WHERE {
  ?game wdt:P1733 ?steam ; wdt:P408 ?engine .
  ?engine rdfs:label ?engineLabel . FILTER(LANG(?engineLabel) = "en")
}"""
WIKIDATA_YEARS = """
SELECT ?steam (MIN(YEAR(?date)) AS ?year) WHERE {
  ?game wdt:P1733 ?steam ; wdt:P577 ?date .
} GROUP BY ?steam"""
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def default_cache() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "steamtrain-ml"


def get(url: str, data: bytes | None = None, headers: dict | None = None) -> bytes:
    req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return resp.read()


def dump_date(name: str):
    m = re.match(r"reports_([a-z]{3})(\d+)_(\d{4})\.tar\.gz$", name)
    return (int(m.group(3)), MONTHS[m.group(1)], int(m.group(2))) if m else None


def fetch_protondb(cache: Path, force: bool) -> Path:
    listing = json.loads(get(PROTONDB_LIST))
    dumps = sorted((d for d in listing if dump_date(d["name"])), key=lambda d: dump_date(d["name"]))
    latest = dumps[-1]["name"]
    out = cache / "protondb" / latest.replace(".tar.gz", ".json")
    if out.exists() and not force:
        print(f"protondb: {out.name} already cached")
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        tgz = out.with_suffix(".tar.gz")
        print(f"protondb: downloading {latest} ...")
        tgz.write_bytes(get(PROTONDB_RAW.format(name=latest)))
        with tarfile.open(tgz) as tar:
            member = next(m for m in tar.getmembers() if m.name.endswith("reports_piiremoved.json"))
            if not member.isfile():
                raise SystemExit("protondb: unexpected archive member type")
            with tar.extractfile(member) as src:
                out.write_bytes(src.read())
        tgz.unlink()
    latest_link = cache / "protondb" / "latest.json"
    latest_link.unlink(missing_ok=True)
    latest_link.symlink_to(out.name)
    return out


def fetch_awacy(cache: Path) -> Path:
    out = cache / "awacy" / "games.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(get(AWACY_RAW))
    print(f"awacy: {len(json.loads(out.read_bytes()))} games")
    return out


def sparql_csv(query: str, attempts: int = 3) -> list[dict]:
    body = urllib.parse.urlencode({"query": query}).encode()
    for i in range(attempts):
        try:
            text = get(WIKIDATA, data=body, headers={"Accept": "text/csv"}).decode()
            return list(csv.DictReader(io.StringIO(text)))
        except (http.client.IncompleteRead, urllib.error.URLError) as e:
            if i == attempts - 1:
                raise
            print(f"wikidata: retry after {e!r}")
            time.sleep(10 * (i + 1))
    return []


def fetch_wikidata(cache: Path) -> Path:
    out = cache / "wikidata" / "steam_engine_year.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    rows: dict[str, dict] = {}
    for r in sparql_csv(WIKIDATA_ENGINES):
        steam = r["steam"].strip()
        if steam.isdigit():
            rows.setdefault(steam, {"engines": [], "year": None})["engines"].append(r["engineLabel"])
    for r in sparql_csv(WIKIDATA_YEARS):
        steam = r["steam"].strip()
        if steam.isdigit() and r["year"]:
            rows.setdefault(steam, {"engines": [], "year": None})["year"] = int(float(r["year"]))
    out.write_text(json.dumps(rows))
    print(f"wikidata: {len(rows)} steam apps, {sum(1 for r in rows.values() if r['engines'])} with an engine")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, default=default_cache())
    ap.add_argument("--force", action="store_true", help="re-download the ProtonDB dump even if cached")
    args = ap.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    fetch_protondb(args.cache, args.force)
    fetch_awacy(args.cache)
    fetch_wikidata(args.cache)
    print(f"cache: {args.cache}")


if __name__ == "__main__":
    main()
