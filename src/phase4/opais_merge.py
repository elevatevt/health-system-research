"""Phase 4: merge OPAIS 340B registration onto the final health-system list.

Rewritten 2026-12-10 on the Legion from the 2026-10-02 description (the Surface's original was never
pushed). Method, as recorded then:
  - match each member hospital's CCN to the OPAIS Medicare provider number, hospital entity types only;
  - fall back to an exact normalized name + state match for members the CCN does not find (AHRQ linkage
    carries a non-hospital CCN for some members: CAH conversions, merged CCNs);
  - roll up to the system.

A hospital counts as REGISTERED when at least one matched OPAIS record is participating. One whose
matches are all non-participating counts as terminated. Systems whose members are never found are
blank-safe: the counts are 0, and opais_as_of is still filled, because the merge ran.

Usage:  python src/phase4/opais_merge.py <OPAIS CoveredEntityJson .zip or .json>
Writes: outputs/final_nonprofit_systems_340b.csv, outputs/phase4_opais_hospital_matches.csv
"""
import csv, io, json, re, sys, zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "outputs"
HOSPITAL_TYPES = {"DSH", "CAH", "PED", "CAN", "RRC", "SCH"}  # 340B hospital entity types


def load_entities(path):
    p = Path(path)
    if p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p) as z:
            name = next(n for n in z.namelist() if n.lower().endswith(".json"))
            data = json.loads(z.read(name).decode("utf-8-sig"))
    else:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    return data["coveredEntities"] if isinstance(data, dict) else data


def as_of(path):
    m = re.search(r"(20\d{2})(\d{2})(\d{2})", Path(path).name)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def ccn(v):
    s = re.sub(r"[^0-9A-Za-z]", "", str(v or "")).upper()
    return s.zfill(6) if s.isdigit() and len(s) <= 6 else s


def norm_name(v):
    s = re.sub(r"[^A-Z0-9 ]", " ", str(v or "").upper())
    s = re.sub(r"\b(INC|LLC|THE|CORP|CORPORATION)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def medicare_no(ce):
    for k, v in ce.items():
        if "medicare" in k.lower() and isinstance(v, (str, int)) and str(v).strip():
            return ccn(v)
    return ""


def is_participating(ce):
    return str(ce.get("participating", "")).strip().upper() in ("TRUE", "1", "YES")


def main(src):
    ents = [e for e in load_entities(src) if str(e.get("entityType", "")).upper() in HOSPITAL_TYPES]
    by_ccn, by_name = defaultdict(list), defaultdict(list)
    for e in ents:
        m = medicare_no(e)
        if m:
            by_ccn[m].append(e)
        st = (e.get("streetAddress") or {}).get("state", "")
        by_name[(norm_name(e.get("name")), st)].append(e)
    print(f"OPAIS hospital-type records: {len(ents)}; with a Medicare number: {sum(map(len, by_ccn.values()))}")

    asof = as_of(src)
    members = list(csv.DictReader(open(OUT / "nonprofit_member_hospitals.csv", encoding="utf-8")))
    sysagg = defaultdict(lambda: {"checked": 0, "reg": 0, "term": 0, "ids": set(), "types": set(),
                                  "children": set(), "cps": set(), "names": []})
    rows, how_count = [], defaultdict(int)
    for h in members:
        hits, how = by_ccn.get(ccn(h["ccn"]), []), "ccn"
        if not hits:
            hits, how = by_name.get((norm_name(h["hospital_name"]), h["hospital_state"]), []), "name"
        if not hits:
            how = ""
        part = [e for e in hits if is_participating(e)]
        a = sysagg[h["system_id"]]
        a["checked"] += 1
        status = "registered" if part else ("terminated" if hits else "not found")
        if part:
            a["reg"] += 1
            a["names"].append(h["hospital_name"])
            how_count[how] += 1
            for e in part:
                a["ids"].add(e["id340B"])
                a["types"].add(str(e["entityType"]).upper())
                if not re.fullmatch(r"[A-Z]+\d+", e["id340B"]):  # DSH020012C, CAH361331-02: child sites
                    a["children"].add(e["id340B"])
                for cp in e.get("contractPharmacies") or []:
                    end = str(cp.get("terminationDate") or "")[:10]
                    if not end or end > asof:  # active on the export date
                        a["cps"].add(cp.get("pharmacyId") or cp.get("id") or json.dumps(cp, sort_keys=True))
        elif hits:
            a["term"] += 1
        rows.append({"system_id": h["system_id"], "ccn": h["ccn"], "hospital_name": h["hospital_name"],
                     "hospital_state": h["hospital_state"], "match": how, "status": status,
                     "id340B": "; ".join(sorted(e["id340B"] for e in (part or hits)))})

    with open(OUT / "phase4_opais_hospital_matches.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader(); w.writerows(rows)

    final = list(csv.DictReader(open(OUT / "final_nonprofit_systems.csv", encoding="utf-8")))
    cols = list(final[0]) + ["opais_as_of", "opais_hospitals_checked", "opais_340b_hospitals", "opais_terminated_hospitals",
                             "opais_340b_ids", "opais_entity_types", "opais_child_sites", "opais_contract_pharmacies",
                             "opais_340b_hospital_names"]
    for r in final:
        a = sysagg.get(r["system_id"])
        r.update({"opais_as_of": asof,
                  "opais_hospitals_checked": a["checked"] if a else 0,
                  "opais_340b_hospitals": a["reg"] if a else 0,
                  "opais_terminated_hospitals": a["term"] if a else 0,
                  "opais_340b_ids": "; ".join(sorted(a["ids"])) if a else "",
                  "opais_entity_types": ", ".join(sorted(a["types"])) if a else "",
                  "opais_child_sites": len(a["children"]) if a else 0,
                  "opais_contract_pharmacies": len(a["cps"]) if a else 0,
                  "opais_340b_hospital_names": "; ".join(a["names"]) if a else ""})
    with open(OUT / "final_nonprofit_systems_340b.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader(); w.writerows(final)

    reg = sum(1 for r in rows if r["status"] == "registered")
    term = sum(1 for r in rows if r["status"] == "terminated")
    in_scope = [r for r in final if r["sp_tier"] in ("None found", "Infusion or home infusion only", "Owned, not accredited")
                and not r.get("absorbed_into_system_id")]
    print(f"OPAIS as of {asof}: {reg} of {len(rows)} member hospitals registered "
          f"({how_count['ccn']} by CCN, {how_count['name']} by name), {term} terminated-only")
    print(f"systems with >=1 registered hospital: {sum(1 for r in final if int(r['opais_340b_hospitals']) > 0)}/{len(final)}; "
          f"in-scope: {sum(1 for r in in_scope if int(r['opais_340b_hospitals']) > 0)}/{len(in_scope)}")


if __name__ == "__main__":
    main(sys.argv[1])
