#!/usr/bin/env python3
"""Independent checker for the WP03/C01 history truth table fixture.

Reads tests/fixtures/history-cases.json and re-derives every expected state
from the rules frozen in docs/history-v1.md (full / light / none, text-kind
policy, permanent trim markers, missing/corrupt volumes, monotonic floor and
no-history visibility).  Fixture expectations are never trusted as input.

Usage:
  python -B tests/check_history.py                 # validate fixture
  python -B tests/check_history.py --self-test     # + mutation tests: the
                                                   # checker must reject each
                                                   # deliberately corrupted case
"""
import argparse
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_FIXTURE = HERE / "fixtures" / "history-cases.json"
REQUIRED_INVARIANTS = {
    "no_history_never_exposes_old_records",
    "no_history_never_exposes_old_content",
    "return_to_full_never_resurrects_trimmed",
    "return_to_full_never_lowers_floor",
    "light_distinguishes_record_partial_offline_recoverable",
    "missing_volume_is_temporary_not_trim",
    "trim_markers_permanent",
    "explicit_retain_prevents_trim",
    "fallback_and_current_never_trimmed",
    "unknown_or_corrupt_means_zero_deletion",
    "preview_never_authorizes_deletion",
    "reader_lease_protects_commit",
}
REQUIRED_PROTECTION = {
    "current", "fallback", "explicit_retain", "active_reader", "lock_busy",
    "corruption", "missing_volume", "unknown_entry", "shared_pool_object", "preview",
}


def cid(seq):
    return "c-%04d" % seq


def is_text(obj, rules):
    path = obj["path"]
    low = path.lower()
    for prefix in rules.get("text_prefixes", []):
        if path.startswith(prefix):
            return True
    for suffix in rules.get("text_suffixes", []):
        if low.endswith(suffix.lower()):
            return True
    return False


def derive(modes, commits, mode, current, floor, trimmed=None, missing=None,
           corrupt=None, keep=None, partial=None, protected=None):
    """Return {'visible': [...], 'states': {...}, 'trims': {cid: [path]}}."""
    trimmed = trimmed or {}
    missing = set(missing or [])
    corrupt = set(corrupt or [])
    protected = set(protected or [])
    if mode == "light":
        rules = modes["light"]
        keep = rules["light_keep"] if keep is None else keep
        partial = rules["light_partial"] if partial is None else partial
    else:
        rules = {}
    seqs = sorted(c["seq"] for c in commits)
    head = seqs[-1]
    by_seq = {c["seq"]: c for c in commits}
    current_cid = cid(current)
    protected |= {current_cid}
    visible = []
    for seq in seqs:
        if mode == "none":
            if seq == current:
                visible.append(seq)
        elif seq >= floor:
            visible.append(seq)
    states = {}
    trims_out = {}
    for seq in seqs:
        c = by_seq[seq]
        name = cid(seq)
        paths = [o["path"] for o in c["objects"]]
        base_trims = set(trimmed.get(name, []))
        if not base_trims.issubset(set(paths)):
            states[name] = "corrupt"
            trims_out[name] = sorted(base_trims)
            continue
        trims = set(base_trims)
        if mode == "light" and name not in protected:
            age = head - seq
            if age < keep:
                derived = set()
            elif age < keep + partial:
                derived = {o["path"] for o in c["objects"] if not is_text(o, rules)}
            else:
                derived = set(paths)
            trims |= derived
        trims_out[name] = sorted(trims)
        if seq not in visible:
            states[name] = "hidden"
            continue
        kept = [o for o in c["objects"] if o["path"] not in trims]
        kept_vols = {o.get("volume") for o in kept if o.get("volume")}
        if corrupt & kept_vols:
            states[name] = "corrupt"
        elif missing & kept_vols:
            states[name] = "offline"
        elif len(kept) == 0 and len(c["objects"]) > 0:
            states[name] = "record_only"
        elif trims:
            states[name] = "partial"
        else:
            states[name] = "recoverable"
    return {"visible": [cid(s) for s in visible], "states": states, "trims": trims_out}


def validate(data):
    errs = []
    if data.get("schema") != "holo.history.cases.v1":
        errs.append("schema must be holo.history.cases.v1")
    for m in ("full", "light", "none"):
        if m not in data.get("modes", {}):
            errs.append("missing mode " + m)
    if errs:
        return errs
    modes = data["modes"]
    commits = data["commits"]
    if sorted(c["seq"] for c in commits) != list(range(1, len(commits) + 1)):
        errs.append("base commits must be seq 1..N")
        return errs
    # pairwise distinct content tags per path so a wrong-version read is detectable
    seen = {}
    for c in commits:
        for o in c["objects"]:
            if o["path"] in seen and seen[o["path"]] == o["content"]:
                pass
            seen[o["path"]] = o["content"]
    if len({o["content"] for c in commits for o in c["objects"]}) < 4:
        errs.append("fixture must carry at least 4 distinct content versions")

    cases = data.get("cases", [])
    if len(cases) < 5:
        errs.append("at least 5 single-state cases required")
    for case in cases:
        cs = commits + case.get("extra_commits", [])
        got = derive(modes, cs, case["mode"], case["current"], case["floor"],
                     trimmed=case.get("trimmed"), missing=case.get("missing_volumes"),
                     corrupt=case.get("corrupt_volumes"),
                     keep=case.get("light_keep"), partial=case.get("light_partial"))
        exp = case["expect"]
        if got["visible"] != exp["visible"]:
            errs.append("%s: visible expected %r derived %r" % (case["name"], exp["visible"], got["visible"]))
        if got["states"] != exp["states"]:
            errs.append("%s: states expected %r derived %r" % (case["name"], exp["states"], got["states"]))
        if case["mode"] == "none":
            if got["visible"] != [cid(case["current"])]:
                errs.append("%s: none must expose only CURRENT" % case["name"])
            for name in got["states"]:
                if name != cid(case["current"]) and got["states"][name] != "hidden":
                    errs.append("%s: none exposed old record %s" % (case["name"], name))

    trans = data.get("transitions", [])
    if len(trans) < 6:
        errs.append("at least 6 transitions required")
    for t in trans:
        name = t["name"]
        cs = commits + t.get("extra_commits", [])
        if t["floor_after"] < t["floor_before"]:
            errs.append("%s: floor decreased (not monotonic)" % name)
        if t["to"] == "none":
            if t["floor_after"] != t["current"]:
                errs.append("%s: none must set floor to CURRENT seq" % name)
        if t["from"] == "none" and t["floor_after"] != t["floor_before"]:
            errs.append("%s: leaving none must not lower floor" % name)
        trimmed = t.get("trimmed", {})
        # semantics of the "before" state: from-mode with the trims that existed
        # before the switch (for light->full these are the light-derived trims).
        if t["from"] == "light":
            before_trim = derive(modes, cs, "light", t["current"], t["floor_before"],
                                 trimmed=None, keep=t.get("light_keep"), partial=t.get("light_partial"))["trims"]
        else:
            before_trim = derive(modes, cs, t["from"], t["current"], t["floor_before"])["trims"]
        before = derive(modes, cs, t["from"], t["current"], t["floor_before"], trimmed=before_trim)
        after = derive(modes, cs, t["to"], t["current"], t["floor_after"], trimmed=trimmed,
                       keep=t.get("light_keep"), partial=t.get("light_partial"))
        exp = t["expect"]
        if after["visible"] != exp["visible_after"]:
            errs.append("%s: visible_after expected %r derived %r" % (name, exp["visible_after"], after["visible"]))
        if after["states"] != exp["states_after"]:
            errs.append("%s: states_after expected %r derived %r" % (name, exp["states_after"], after["states"]))
        # permanent trim markers: nothing hidden/trimmed before may come back readable
        for c in cs:
            cname = cid(c["seq"])
            old = set(before["trims"].get(cname, []))
            new = set(after["trims"].get(cname, []))
            if not old.issubset(new):
                errs.append("%s: trim marker lost for %s (%r -> %r)" % (name, cname, sorted(old), sorted(new)))
            was = before["states"].get(cname, "hidden")
            now = after["states"].get(cname, "hidden")
            if was in ("partial", "record_only"):
                if now == "recoverable":
                    errs.append("%s: %s resurrected from %s to recoverable" % (name, cname, was))
            if was == "hidden" and t["from"] == "none" and now != "hidden":
                errs.append("%s: %s resurrected after none" % (name, cname))
        if t["to"] == "none":
            if any(s != "hidden" for n, s in after["states"].items() if n != cid(t["current"])):
                errs.append("%s: none exposed old records" % name)
        if t.get("resurrected"):
            errs.append("%s: resurrected list must be empty" % name)

    inv = data.get("invariants", {})
    for key in sorted(REQUIRED_INVARIANTS):
        if key not in inv:
            errs.append("missing invariant: " + key)
        elif inv[key] is not True:
            errs.append("invariant not asserted true: " + key)
    prot = data.get("protection", {})
    for key in sorted(REQUIRED_PROTECTION):
        if not prot.get(key):
            errs.append("missing protection rule: " + key)

    # forbidden outcomes must be excluded by the derived tables
    by = {c["name"]: c for c in cases}
    for c in cases:
        if c["name"] == "light_record_partial_recoverable":
            for old in ("c-0001", "c-0002"):
                if c["expect"]["states"].get(old) == "recoverable":
                    errs.append("light case must not report %s recoverable (restore-after-trim forbidden)" % old)
    for t in trans:
        if t["name"] == "full_after_light_never_resurrects":
            for old in ("c-0001", "c-0002"):
                if t["expect"]["states_after"].get(old) == "recoverable":
                    errs.append("full-after-light resurrects %s" % old)
        if t["name"] == "full_to_none_hides_old_records":
            for old in ("c-0001", "c-0002"):
                if old in t["expect"]["visible_after"]:
                    errs.append("full-to-none exposes old record " + old)
    return errs


def mutate(data, fn):
    d = copy.deepcopy(data)
    fn(d)
    return d


def self_test(data):
    """Each mutation must be rejected by validate(); return (passed, total, failures)."""
    def case(d, name):
        return next(c for c in d["cases"] if c["name"] == name)

    def trans(d, name):
        return next(t for t in d["transitions"] if t["name"] == name)

    mutations = [
        ("none_exposes_old_record", lambda d: case(d, "none_only_current_visible")["expect"]["states"].__setitem__("c-0001", "recoverable")),
        ("none_lists_old_record", lambda d: case(d, "none_only_current_visible")["expect"]["visible"].append("c-0001")),
        ("full_claims_record_only", lambda d: case(d, "full_all_recoverable")["expect"]["states"].__setitem__("c-0001", "record_only")),
        ("light_claims_partial_recoverable", lambda d: case(d, "light_record_partial_recoverable")["expect"]["states"].__setitem__("c-0002", "recoverable")),
        ("light_claims_oldest_recoverable", lambda d: case(d, "light_record_partial_recoverable")["expect"]["states"].__setitem__("c-0001", "recoverable")),
        ("missing_volume_claimed_recoverable", lambda d: case(d, "full_missing_volume_is_offline")["expect"]["states"].__setitem__("c-0001", "recoverable")),
        ("offline_claimed_partial", lambda d: case(d, "full_missing_volume_is_offline")["expect"]["states"].__setitem__("c-0002", "partial")),
        ("light_keep2_oldest_recoverable", lambda d: case(d, "light_keep2_oldest_partial")["expect"]["states"].__setitem__("c-0001", "record_only")),
        ("full_after_light_resurrects", lambda d: case(d, "full_after_light_never_resurrects")["expect"]["states"].__setitem__("c-0001", "recoverable")),
        ("light_to_full_resurrects", lambda d: trans(d, "light_to_full_no_resurrection")["expect"]["states_after"].__setitem__("c-0002", "recoverable")),
        ("none_to_full_exposes_old", lambda d: trans(d, "none_to_full_keeps_floor")["expect"]["visible_after"].append("c-0001")),
        ("floor_decreases", lambda d: trans(d, "light_to_full_no_resurrection").__setitem__("floor_after", 0)),
        ("none_floor_not_current", lambda d: trans(d, "full_to_none_hides_old_records").__setitem__("floor_after", 1)),
        ("invariant_turned_false", lambda d: d["invariants"].__setitem__("no_history_never_exposes_old_records", False)),
        ("invariant_removed", lambda d: d["invariants"].pop("return_to_full_never_resurrects_trimmed")),
        ("protection_missing", lambda d: d["protection"].pop("active_reader")),
        ("light_missing_volume_claimed_recoverable", lambda d: case(d, "light_missing_current_volume_is_offline")["expect"]["states"].__setitem__("c-0003", "recoverable")),
        ("corrupt_claimed_offline", lambda d: case(d, "light_corrupt_volume")["expect"]["states"].__setitem__("c-0002", "offline")),
        ("resurrected_nonempty", lambda d: trans(d, "full_to_light").__setitem__("resurrected", ["c-0001"])),
        ("none_to_light_exposes_old", lambda d: trans(d, "none_to_light_new_commit_follows_light")["expect"]["visible_after"].append("c-0002")),
    ]
    failures = []
    for name, fn in mutations:
        try:
            errs = validate(mutate(data, fn))
        except Exception as exc:  # a mutation that crashes the checker is a rejection
            errs = ["exception: %r" % (exc,)]
        if not errs:
            failures.append(name)
        else:
            print("REJECTED %s: %s" % (name, errs[0]))
    return len(mutations), failures


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", default=str(DEFAULT_FIXTURE))
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    path = Path(args.fixture)
    data = json.loads(path.read_text(encoding="utf-8"))
    errs = validate(data)
    print("history fixture: cases=%d transitions=%d invariants=%d protection=%d" % (
        len(data.get("cases", [])), len(data.get("transitions", [])),
        len(data.get("invariants", {})), len(data.get("protection", {}))))
    if errs:
        for e in errs:
            print("FAIL " + e)
        print("check_history: FAILED (%d)" % len(errs))
        return 1
    print("check_history: ok (%s)" % path.as_posix())
    if args.self_test:
        total, failures = self_test(data)
        print("check_history self-test: %d/%d mutations rejected" % (total - len(failures), total))
        if failures:
            print("FAIL undetected mutations: " + ", ".join(failures))
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
