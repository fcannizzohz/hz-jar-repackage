#!/usr/bin/env python3
"""
hzjar - inspect and repackage the Hazelcast Enterprise shaded jar.

Sub-commands
  list      list the third-party dependencies bundled (and relocated) inside the jar
  plan      generate a Maven/Shade reactor that swaps one or more bundled deps for newer versions
  linkage   static binary-compatibility check of a jar (optionally diffed against a baseline jar)
  diff      compare two jars entry by entry (what changed after repackaging)

Only the Python standard library is used. Original artifacts needed for matching are taken from
the local Maven repository (~/.m2/repository) or downloaded from Maven Central into build/cache.
"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import struct
import sys
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
M2 = Path(os.environ.get("M2_REPO", str(Path.home() / ".m2" / "repository")))
CENTRAL = os.environ.get("MAVEN_CENTRAL_URL", "https://repo1.maven.org/maven2").rstrip("/")
CACHE = Path(os.environ.get("HZJAR_CACHE", str(ROOT / "build" / "cache")))

VERSIONED = re.compile(r"^META-INF/versions/(\d+)/(.*)$")

# Libraries that Hazelcast relocates *without* keeping their META-INF/maven/**/pom.properties.
# "names" are the display names used in the jar's THIRD-PARTY.txt, used to recover the version.
KNOWN_UNDECLARED = [
    {"g": "org.jctools", "a": "jctools-core", "names": ["jctools", "JCTools Core"]},
    {"g": "org.agrona", "a": "agrona", "names": ["agrona", "Agrona"]},
    {"g": "org.objenesis", "a": "objenesis", "names": ["objenesis", "Objenesis"]},
    {"g": "org.apache.commons", "a": "commons-math3", "names": ["Apache Commons Math"]},
    {"g": "org.apache.commons", "a": "commons-rng-client-api", "names": ["Apache Commons RNG Client API"]},
    {"g": "org.apache.commons", "a": "commons-rng-sampling", "names": ["Apache Commons RNG Sampling"]},
    {"g": "org.apache.commons", "a": "commons-rng-core", "names": ["Apache Commons RNG Core"]},
    {"g": "org.apache.commons", "a": "commons-rng-simple", "names": ["Apache Commons RNG Simple"]},
    {"g": "org.apache.commons", "a": "commons-numbers-core", "names": ["Apache Commons Numbers Core"]},
    {"g": "org.apache.commons", "a": "commons-numbers-combinatorics", "names": ["Apache Commons Numbers Combinatorics"]},
    {"g": "org.apache.commons", "a": "commons-numbers-rootfinder", "names": ["Apache Commons Numbers Root Finder"]},
    # declared ones too, only so that THIRD-PARTY.txt names can be matched to coordinates
    {"g": "org.apache.commons", "a": "commons-numbers-fraction", "names": ["Apache Commons Numbers Fraction"]},
    {"g": "org.apache.commons", "a": "commons-numbers-gamma", "names": ["Apache Commons Numbers Gamma"]},
    {"g": "org.apache.commons", "a": "commons-statistics-distribution", "names": ["Apache Commons Statistics Distribution"]},
    {"g": "com.fasterxml.woodstox", "a": "woodstox-core", "names": ["Woodstox"]},
    {"g": "org.codehaus.woodstox", "a": "stax2-api", "names": ["Stax2 API"]},
    {"g": "io.github.jbellis", "a": "jvector-base", "names": ["JVector"]},
]

# Artifacts whose pom.properties name a module that is not published on its own
ALIASES = {
    ("io.github.jbellis", "jvector-base"): ("io.github.jbellis", "jvector"),
}

JDK_PREFIXES = ("java/", "javax/", "jdk/", "sun/", "com/sun/", "org/w3c/", "org/xml/", "org/ietf/", "org/omg/")


def log(*a):
    print(*a, file=sys.stderr)


# --------------------------------------------------------------------------------------------
# Maven artifact access
# --------------------------------------------------------------------------------------------

def artifact_path(g, a, v, ext="jar", classifier=None):
    name = f"{a}-{v}" + (f"-{classifier}" if classifier else "") + f".{ext}"
    return f"{g.replace('.', '/')}/{a}/{v}/{name}"


def fetch(g, a, v, ext="jar", quiet=False):
    """Return a local path to g:a:v (local Maven repo first, then Maven Central into the cache)."""
    rel = artifact_path(g, a, v, ext)
    for base in (M2, CACHE):
        p = base / rel
        if p.is_file() and p.stat().st_size > 0:
            return p
    if (g, a) in ALIASES:
        ag, aa = ALIASES[(g, a)]
        try:
            return fetch(ag, aa, v, ext, quiet)
        except RuntimeError:
            pass
    url = f"{CENTRAL}/{rel}"
    dest = CACHE / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not quiet:
        log(f"  downloading {g}:{a}:{v}:{ext}")
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            data = r.read()
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"cannot fetch {url}: {e}") from e
    dest.write_bytes(data)
    return dest


def remote_versions(g, a):
    url = f"{CENTRAL}/{g.replace('.', '/')}/{a}/maven-metadata.xml"
    with urllib.request.urlopen(url, timeout=60) as r:
        root = ET.fromstring(r.read())
    return [v.text for v in root.iter("version")]


def pom_dependencies(g, a, v):
    """Direct compile/runtime, non-optional dependencies declared in the artifact's pom (best effort,
    property and parent resolution is shallow)."""
    try:
        pom = fetch(g, a, v, "pom", quiet=True)
    except RuntimeError:
        return []
    ns = {"m": "http://maven.apache.org/POM/4.0.0"}
    root = ET.parse(pom).getroot()
    deps = []
    for d in root.findall("m:dependencies/m:dependency", ns):
        def t(tag):
            e = d.find(f"m:{tag}", ns)
            return e.text.strip() if e is not None and e.text else None
        scope = t("scope") or "compile"
        if scope not in ("compile", "runtime") or (t("optional") or "false") == "true":
            continue
        deps.append(f"{t('groupId')}:{t('artifactId')}")
    return deps


# --------------------------------------------------------------------------------------------
# Minimal class-file parser (constant pool, hierarchy, members, member references)
# --------------------------------------------------------------------------------------------

class ClassInfo:
    __slots__ = ("name", "access", "super", "interfaces", "fields", "methods", "class_refs", "member_refs")

    def is_interface(self):
        return bool(self.access & 0x0200)

    def is_abstract(self):
        return bool(self.access & 0x0400)


def parse_class(data):
    if data[:4] != b"\xca\xfe\xba\xbe":
        raise ValueError("not a class file")
    pos = 8
    (cp_count,) = struct.unpack_from(">H", data, pos)
    pos += 2
    cp = [None] * cp_count
    i = 1
    while i < cp_count:
        tag = data[pos]
        pos += 1
        if tag == 1:
            (ln,) = struct.unpack_from(">H", data, pos)
            pos += 2
            cp[i] = ("utf8", data[pos:pos + ln].decode("utf-8", errors="replace"))
            pos += ln
        elif tag in (3, 4):
            pos += 4
        elif tag in (5, 6):
            pos += 8
            i += 1
        elif tag in (7, 8, 16, 19, 20):
            (idx,) = struct.unpack_from(">H", data, pos)
            cp[i] = ({7: "class", 8: "string", 16: "mtype", 19: "module", 20: "package"}[tag], idx)
            pos += 2
        elif tag in (9, 10, 11, 12, 17, 18):
            a, b = struct.unpack_from(">HH", data, pos)
            cp[i] = ({9: "field", 10: "method", 11: "imethod", 12: "nat", 17: "dyn", 18: "indy"}[tag], a, b)
            pos += 4
        elif tag == 15:
            pos += 3
        else:
            raise ValueError(f"bad constant pool tag {tag}")
        i += 1

    def utf(idx):
        return cp[idx][1]

    def cls(idx):
        return utf(cp[idx][1])

    ci = ClassInfo()
    ci.access, this_idx, super_idx = struct.unpack_from(">HHH", data, pos)
    pos += 6
    ci.name = cls(this_idx)
    ci.super = cls(super_idx) if super_idx else None
    (n,) = struct.unpack_from(">H", data, pos)
    pos += 2
    ci.interfaces = [cls(struct.unpack_from(">H", data, pos + 2 * k)[0]) for k in range(n)]
    pos += 2 * n

    def members():
        nonlocal pos
        (cnt,) = struct.unpack_from(">H", data, pos)
        pos += 2
        out = []
        for _ in range(cnt):
            acc, ni, di, ac = struct.unpack_from(">HHHH", data, pos)
            pos += 8
            for _ in range(ac):
                _, ln = struct.unpack_from(">HI", data, pos)
                pos += 6 + ln
            out.append((utf(ni), utf(di), acc))
        return out

    ci.fields = members()
    ci.methods = members()
    ci.class_refs = set()
    ci.member_refs = set()
    for e in cp:
        if not e:
            continue
        if e[0] == "class":
            n = utf(e[1])
            if n.startswith("["):
                m = re.search(r"L([^;]+);", n)
                if not m:
                    continue
                n = m.group(1)
            ci.class_refs.add(n)
        elif e[0] in ("field", "method", "imethod"):
            owner = cls(e[1])
            nat = cp[e[2]]
            ci.member_refs.add((e[0], owner, utf(nat[1]), utf(nat[2])))
    return ci


def signature(ci, strip_prefix=""):
    """Prefix-independent API fingerprint of a class: hierarchy + member names/descriptors."""
    def s(x):
        return x.replace(strip_prefix, "") if strip_prefix and x else x
    return (
        s(ci.name), s(ci.super), tuple(sorted(s(i) for i in ci.interfaces)),
        tuple(sorted((n, s(d)) for n, d, _ in ci.fields)),
        tuple(sorted((n, s(d)) for n, d, _ in ci.methods)),
    )


# --------------------------------------------------------------------------------------------
# Jar model
# --------------------------------------------------------------------------------------------

class Jar:
    def __init__(self, path):
        self.path = Path(path)
        self.zf = zipfile.ZipFile(self.path)
        self.names = [n for n in self.zf.namelist()]
        self.nameset = set(self.names)
        self._parsed = {}

    def read(self, name):
        return self.zf.read(name)

    def classes(self, include_versioned=False):
        for n in self.names:
            if n.endswith(".class") and not n.endswith("module-info.class"):
                if not include_versioned and n.startswith("META-INF/versions/"):
                    continue
                yield n

    def parse(self, name):
        if name not in self._parsed:
            self._parsed[name] = parse_class(self.read(name))
        return self._parsed[name]

    def pom_properties(self):
        out = []
        for n in self.names:
            if n.startswith("META-INF/maven/") and n.endswith("/pom.properties"):
                props = {}
                for line in self.read(n).decode("utf-8", "replace").splitlines():
                    if "=" in line and not line.startswith("#"):
                        k, v = line.split("=", 1)
                        props[k.strip()] = v.strip()
                if {"groupId", "artifactId", "version"} <= props.keys():
                    out.append({"g": props["groupId"], "a": props["artifactId"], "v": props["version"], "entry": n})
        return out

    def third_party(self):
        """name -> version from THIRD-PARTY.txt (Hazelcast's license report)."""
        out = {}
        if "THIRD-PARTY.txt" not in self.nameset:
            return out
        for line in self.read("THIRD-PARTY.txt").decode("utf-8", "replace").splitlines():
            m = re.match(r"^\s{2}(\S.*?):(\S+)\s*$", line)
            if m:
                out[m.group(1)] = m.group(2)
        return out


def shaded_prefixes(jar):
    """Find modern shaded prefixes and the legacy com.hazelcast relocation."""
    pref = set()
    if {"com/hazelcast/com/fasterxml/jackson/core/JsonFactory.class",
        "com/hazelcast/org/json/JSONObject.class"} & jar.nameset:
        pref.add("com/hazelcast/")
    for n in jar.classes():
        parts = n.split("/")
        for k, p in enumerate(parts[:-1]):
            if p == "shaded":
                pref.add("/".join(parts[:k + 1]) + "/")
    return sorted(pref, key=len)


def package_of(path):
    return path.rsplit("/", 1)[0] if "/" in path else ""


def package_roots(packages):
    """Minimal set of packages such that every given package is one of them or a sub-package."""
    roots = []
    for p in sorted(set(packages)):
        if not any(p == r or p.startswith(r + "/") for r in roots):
            roots.append(p)
    return roots


# --------------------------------------------------------------------------------------------
# Attribution: which entries of the shaded jar come from which original artifact
# --------------------------------------------------------------------------------------------

def match_artifact(hz, dep_jar_path, prefixes):
    """Find where the classes of an original artifact live inside the shaded jar.

    Returns a list of locations, one per prefix where classes were found:
      {prefix, matched, total, entries[], roots[], services{relocated_name: original_name}}
    """
    dep = Jar(dep_jar_path)
    base = [n for n in dep.classes()]
    versioned = [n for n in dep.classes(include_versioned=True) if n.startswith("META-INF/versions/")]
    locations = []
    for prefix in [""] + prefixes:
        hits = [n for n in base if prefix + n in hz.nameset]
        if not hits:
            continue
        if prefix == "" and len(hits) < len(base) * 0.5:
            continue
        entries = [prefix + n for n in hits]
        for n in versioned:
            m = VERSIONED.match(n)
            cand = f"META-INF/versions/{m.group(1)}/{prefix}{m.group(2)}"
            if cand in hz.nameset:
                entries.append(cand)
        # non-class resources that live in the library's (relocated) packages, e.g. message bundles
        for n in dep.names:
            if not n.endswith("/") and not n.endswith(".class") and not n.startswith("META-INF/") \
                    and prefix and prefix + n in hz.nameset:
                entries.append(prefix + n)
        services = {}
        for n in dep.names:
            if n.startswith("META-INF/services/") and not n.endswith("/"):
                svc = n[len("META-INF/services/"):]
                rel = prefix.replace("/", ".") + svc if prefix else svc
                if "META-INF/services/" + rel in hz.nameset:
                    services[rel] = svc
        locations.append({
            "prefix": prefix,
            "matched": len(hits),
            "total": len(base),
            "entries": sorted(entries),
            "roots": package_roots(package_of(n) for n in base),
            "services": services,
        })
    return locations


def verify_version(hz, location, g, a, v):
    """Compare API signatures of the classes at a location against g:a:v. Returns ratio identical."""
    dep = Jar(fetch(g, a, v, quiet=True))
    prefix = location["prefix"]
    same = total = 0
    for e in location["entries"]:
        if e.startswith("META-INF/") or not e.endswith(".class"):
            continue
        orig = e[len(prefix):]
        if orig not in dep.nameset:
            continue
        total += 1
        try:
            if signature(hz.parse(e), prefix) == signature(dep.parse(orig)):
                same += 1
        except Exception:  # noqa: BLE001
            pass
    hz_classes = [e for e in location["entries"] if not e.startswith("META-INF/") and e.endswith(".class")]
    # penalise candidates missing classes that the shaded jar has
    denom = max(total, len(hz_classes))
    return same / denom if denom else 0.0


def fingerprint(hz, location, g, a, limit=30, around=None):
    """Try recent versions of g:a and return the best-matching ones."""
    try:
        versions = remote_versions(g, a)
    except Exception as e:  # noqa: BLE001
        log(f"  cannot list versions of {g}:{a}: {e}")
        return []
    versions = [v for v in versions if not re.search(r"(?i)(alpha|beta|rc|m\d|snapshot)", v)]
    all_versions = versions
    def mm(v):
        m = re.match(r"(\d+)\.(\d+)", v)
        return (int(m.group(1)), int(m.group(2))) if m else None
    if around and mm(around):
        ma, mi = mm(around)
        near = [v for v in versions if mm(v) and mm(v)[0] == ma and abs(mm(v)[1] - mi) <= 1]
        versions = near[-limit:] if near else versions[-limit:]
    else:
        versions = versions[-limit:]
    scored = []
    for v in versions:
        try:
            scored.append((verify_version(hz, location, g, a, v), v))
        except Exception:  # noqa: BLE001
            continue
    # No exact match near the declared version (the metadata can describe another copy of the library):
    # widen the search one minor version at a time, in both directions, until the API matches exactly.
    if around and mm(around) and (not scored or max(s for s, _ in scored) < 1.0):
        ma, mi = mm(around)
        for d in range(2, 9):
            ring = [v for v in all_versions if mm(v) and mm(v)[0] == ma and abs(mm(v)[1] - mi) == d]
            for v in ring:
                try:
                    scored.append((verify_version(hz, location, g, a, v), v))
                except Exception:  # noqa: BLE001
                    continue
            if scored and max(s for s, _ in scored) >= 1.0:
                break
    if not scored:
        return []
    best = max(s for s, _ in scored)
    return [v for s, v in scored if s == best and s > 0], best


def claim_fingerprinted_entries(hz, loc, g, a, versions):
    """The entries of a location were matched against the declared version of the library. When the classes
    are really another version, also claim the entries only that version has (e.g. jackson-core's
    internal/shaded/fdp/v2_18_1 package), or a replacement would leave them behind in the new jar."""
    entries = set(loc["entries"])
    for v in versions:
        for m in match_artifact(hz, fetch(g, a, v, quiet=True), [loc["prefix"]] if loc["prefix"] else []):
            if m["prefix"] == loc["prefix"]:
                entries.update(m["entries"])
                loc["roots"] = package_roots(loc["roots"] + m["roots"])
                loc["services"].update(m["services"])
    loc["entries"] = sorted(entries)
    loc["entries_count"] = len(entries)


def unclaimed_classes(hz, rep, loc):
    """Classes in the packages of the library at this location that no bundled library accounts for.
    Hazelcast's modules do not count: the license extractor's jar contains its own copy of Jackson."""
    claimed = {e for d in rep["dependencies"] if not d["g"].startswith("com.hazelcast")
               for other in d["locations"] for e in other["entries"]}
    packages = tuple(loc["prefix"] + r + "/" for r in loc["roots"] if r)
    out = []
    for n in hz.classes(include_versioned=True):
        m = VERSIONED.match(n)
        if n not in claimed and packages and (m.group(2) if m else n).startswith(packages):
            out.append(n)
    return out


def analyse(jar_path, do_fingerprint=False):
    hz = Jar(jar_path)
    prefixes = shaded_prefixes(hz)
    declared = hz.pom_properties()
    third = hz.third_party()
    self_coords = [d for d in declared if d["entry"].count("/") and d["g"] == "com.hazelcast" and d["a"] == "hazelcast-enterprise"]
    hz_version = self_coords[0]["v"] if self_coords else "unknown"

    deps = []
    attributed = set()

    def add(g, a, v, source):
        rec = {"g": g, "a": a, "version": v, "version_source": source, "locations": [], "notes": []}
        is_hz_module = g.startswith("com.hazelcast")
        if is_hz_module:
            rec["notes"].append("Hazelcast module (not a third-party dependency)")
        if v:
            try:
                rec["locations"] = match_artifact(hz, fetch(g, a, v), prefixes)
            except RuntimeError as e:
                rec["notes"].append(str(e))
        for loc in rec["locations"]:
            attributed.update(loc["entries"])
            loc["entries_count"] = len(loc["entries"])
        if not rec["locations"] and not is_hz_module:
            rec["notes"].append("classes not found at a plain relocation (probably re-shaded inside another dependency)")
        deps.append(rec)
        return rec

    log(f"Analysing {jar_path}")
    for d in declared:
        if d["g"] == "com.hazelcast" and d["a"] in ("hazelcast-enterprise",):
            continue
        add(d["g"], d["a"], d["v"], "pom.properties")

    for k in KNOWN_UNDECLARED:
        if any(d["g"] == k["g"] and d["a"] == k["a"] for d in deps):
            continue
        v = next((third[n] for n in k["names"] if n in third), None)
        src = "THIRD-PARTY.txt"
        if v is None:
            # quick presence test before spending time on fingerprints: use latest version to locate
            try:
                latest = remote_versions(k["g"], k["a"])[-1]
            except Exception:  # noqa: BLE001
                continue
            locs = match_artifact(hz, fetch(k["g"], k["a"], latest, quiet=True), prefixes)
            if not locs:
                continue
            v, src = None, "unknown"
            rec = {"g": k["g"], "a": k["a"], "version": None, "version_source": src, "locations": locs, "notes": []}
            for loc in locs:
                attributed.update(loc["entries"])
                loc["entries_count"] = len(loc["entries"])
            deps.append(rec)
            continue
        rec = add(k["g"], k["a"], v, src)
        if not rec["locations"]:
            deps.remove(rec)

    # verify / fingerprint versions per location
    for rec in deps:
        if rec["g"].startswith("com.hazelcast"):
            continue
        multi = len(rec["locations"]) > 1
        if multi:
            rec["notes"].append(
                f"present at {len(rec['locations'])} locations; a jar can only carry one pom.properties per artifact, "
                "so the declared version may describe only one of them")
        for loc in rec["locations"]:
            if loc["prefix"] == "":
                loc["note"] = "NOT relocated"
            if rec["version"]:
                ratio = verify_version(hz, loc, rec["g"], rec["a"], rec["version"])
                loc["api_match"] = round(ratio, 3)
            need = (not rec["version"]) or loc.get("api_match", 0) < 0.98
            if need:
                log(f"  fingerprinting {rec['g']}:{rec['a']} at {loc['prefix'] or '<root>'} ...")
                res = fingerprint(hz, loc, rec["g"], rec["a"], around=rec["version"])
                if res:
                    loc["fingerprint"] = {"versions": res[0], "score": round(res[1], 3)}
                    claim_fingerprinted_entries(hz, loc, rec["g"], rec["a"], res[0])
                    attributed.update(loc["entries"])

    # pom.properties carried inside another library's jar (that library embeds it re-shaded)
    for rec in deps:
        if rec["locations"] or rec["g"].startswith("com.hazelcast"):
            continue
        entry = f"META-INF/maven/{rec['g']}/{rec['a']}/pom.properties"
        for other in deps:
            if other is rec or not other["locations"] or not other["version"]:
                continue
            try:
                oj = zipfile.ZipFile(fetch(other["g"], other["a"], other["version"], quiet=True))
            except Exception:  # noqa: BLE001
                continue
            if entry in oj.namelist():
                rec["notes"] = [n for n in rec["notes"] if not n.startswith("classes not found")]
                rec["notes"].append(f"metadata comes from {other['g']}:{other['a']}, which embeds this library "
                                    "under its own internal 'shaded' package; it is replaced together with it")
                rec["embedded_in"] = f"{other['g']}:{other['a']}"
                break

    # unattributed relocated classes
    leftovers = defaultdict(int)
    for n in hz.classes(include_versioned=True):
        if n in attributed:
            continue
        m = VERSIONED.match(n)
        path = m.group(2) if m else n
        for p in reversed(prefixes):
            if path.startswith(p):
                rest = path[len(p):]
                key = p + "/".join(rest.split("/")[:3])
                leftovers[key] += 1
                break
    present = {n for k in KNOWN_UNDECLARED for n in k["names"]
               if any(d["g"] == k["g"] and d["a"] == k["a"] and d["locations"] for d in deps)}
    listed_absent = [f"{k}:{v}" for k, v in third.items() if k not in present]
    return {
        "jar": str(jar_path),
        "hazelcast_version": hz_version,
        "third_party_not_found": listed_absent,
        "shaded_prefixes": prefixes,
        "third_party_txt": third,
        "dependencies": deps,
        "unattributed": dict(sorted(leftovers.items())),
    }


def print_report(rep, verbose=False):
    print(f"Jar:               {rep['jar']}")
    print(f"Hazelcast version: {rep['hazelcast_version']}")
    top = [p for p in rep["shaded_prefixes"] if not any(p != q and p.startswith(q) for q in rep["shaded_prefixes"])]
    print(f"Relocation roots:  {', '.join(p.replace('/', '.').rstrip('.') for p in top)}")
    print()
    rows = []
    for d in rep["dependencies"]:
        if d["g"].startswith("com.hazelcast"):
            continue
        if not d["locations"]:
            rows.append((f"{d['g']}:{d['a']}", d["version"] or "?", d["version_source"],
                         "(inside " + d["embedded_in"] + ")" if d.get("embedded_in") else "not found", "-", "see notes"))
            continue
        for loc in d["locations"]:
            where = loc["prefix"].replace("/", ".").rstrip(".") or "(not relocated)"
            ver = d["version"] or "?"
            check = ""
            if "api_match" in loc:
                check = "verified" if loc["api_match"] >= 0.98 else f"API differs ({loc['api_match']:.0%})"
            fp = loc.get("fingerprint")
            if fp:
                vs = fp["versions"]
                check += (" " if check else "") + f"looks like {vs[0] if len(vs) == 1 else vs[0] + '..' + vs[-1]} ({fp['score']:.0%})"
            rows.append((f"{d['g']}:{d['a']}", ver, d["version_source"], where,
                         f"{loc['matched']}/{loc['total']}", check))
    hdr = ("artifact", "version", "version from", "relocated under", "classes", "check")
    w = [max(len(str(r[i])) for r in rows + [hdr]) for i in range(len(hdr))]
    fmt = "  ".join("{:<%d}" % x for x in w)
    print(fmt.format(*hdr))
    print(fmt.format(*["-" * x for x in w]))
    for r in sorted(rows):
        print(fmt.format(*r))
    print()
    notes = [(f"{d['g']}:{d['a']}", n) for d in rep["dependencies"] for n in d["notes"]
             if not d["g"].startswith("com.hazelcast")]
    if notes:
        print("Notes:")
        for ga, n in notes:
            print(f"  {ga}: {n}")
        print()
    hz_mods = [f"{d['g']}:{d['a']}:{d['version']}" for d in rep["dependencies"] if d["g"].startswith("com.hazelcast")]
    if hz_mods:
        print("Hazelcast modules merged into the jar: " + ", ".join(hz_mods))
    if rep["unattributed"]:
        print("Relocated classes not attributed to any artifact above (package, classes):")
        for k, v in rep["unattributed"].items():
            print(f"  {k.replace('/', '.')}  {v}")
    if rep.get("third_party_not_found"):
        print("Listed in THIRD-PARTY.txt but no classes found in the jar: " + ", ".join(rep["third_party_not_found"]))


# --------------------------------------------------------------------------------------------
# Linkage check
# --------------------------------------------------------------------------------------------

class JdkClasses:
    """Read JDK class files from the jmods of a JDK (LINKAGE_JAVA_HOME, JAVA_HOME, macOS JDK 21/17, java on PATH),
    so that members inherited from JDK types can be verified too."""

    def __init__(self):
        self.source = None
        self._zips = []
        self._cache = {}
        homes = [os.environ.get("LINKAGE_JAVA_HOME"), os.environ.get("JAVA_HOME")]
        for v in ("21", "17", "25"):
            try:
                import subprocess
                homes.append(subprocess.run(["/usr/libexec/java_home", "-v", v], capture_output=True,
                                            text=True).stdout.strip())
            except Exception:  # noqa: BLE001
                pass
        java = shutil.which("java")
        if java:
            homes.append(str(Path(java).resolve().parent.parent))
        for h in homes:
            if h and (Path(h) / "jmods" / "java.base.jmod").is_file():
                self._zips = [zipfile.ZipFile(p) for p in sorted((Path(h) / "jmods").glob("*.jmod"))]
                self.source = str(Path(h) / "jmods")
                break

    def parse(self, cname):
        if cname in self._cache:
            return self._cache[cname]
        ci = None
        for z in self._zips:
            try:
                ci = parse_class(z.read(f"classes/{cname}.class"))
                break
            except KeyError:
                continue
        self._cache[cname] = ci
        return ci


def linkage(jar_path, targets, consumers_exclude=None):
    """Check that every reference into the target packages resolves, and every reference the targets
    make to the rest of the jar.

    targets: list of class-path prefixes (e.g. com/hazelcast/shaded/org/snakeyaml/engine/).
    Returns dict with missing classes, missing members, unimplemented abstract methods and
    external (non-JDK, not in jar) classes referenced from the targets.
    """
    jar = Jar(jar_path)
    index = {}
    for n in jar.classes():
        index[n[:-6]] = n

    jdk = JdkClasses()
    if not jdk.source:
        # every class inherits from java.lang.Object: without the JDK no method can be proved missing
        raise SystemExit("linkage check not possible: no JDK with a jmods directory found (some JDK 24+ builds have none). "
                         "Set LINKAGE_JAVA_HOME to a JDK 17 or 21.")
    prefixes = shaded_prefixes(jar)

    def should_be_in_jar(consumer, ref):
        """A class missing from the jar that a target refers to: is it a broken reference (relocated name, or
        a library that is bundled but was referenced by its original name) or just an external class?"""
        return ref.startswith("com/hazelcast/") or any(consumer.startswith(p) and p + ref in index for p in prefixes)

    def info(cname):
        e = index.get(cname)
        if e:
            return jar.parse(e)
        return jdk.parse(cname)

    def in_targets(cname):
        return any(cname.startswith(t) for t in targets)

    def find_member(owner, name, desc, kind):
        """'ok', 'missing', or 'unverifiable:<class>' when the hierarchy leaves the jar and the JDK."""
        seen = set()
        todo = [owner]
        unknown = None
        while todo:
            c = todo.pop(0)
            if c in seen or c is None:
                continue
            seen.add(c)
            ci = info(c)
            if ci is None:
                unknown = c
                continue
            pool = ci.fields if kind == "field" else ci.methods
            if any(n == name and d == desc for n, d, _ in pool):
                return "ok"
            if name == "<init>":
                break  # constructors are not inherited
            todo.append(ci.super)
            todo.extend(ci.interfaces)
        if unknown and name != "<init>":
            return f"unverifiable:{unknown}"
        return "missing"

    missing_classes = defaultdict(set)
    missing_members = defaultdict(set)
    unverifiable = defaultdict(set)
    external_refs = defaultdict(set)
    abstract_gaps = defaultdict(set)

    for cname, entry in index.items():
        ci = jar.parse(entry)
        consumer_is_target = in_targets(cname)
        for ref in ci.class_refs:
            if consumer_is_target:
                if ref not in index:
                    if should_be_in_jar(cname, ref):
                        missing_classes[ref].add(cname)
                    elif not ref.startswith(JDK_PREFIXES):
                        external_refs[ref].add(cname)
            elif in_targets(ref) and ref not in index:
                missing_classes[ref].add(cname)
        for kind, owner, name, desc in ci.member_refs:
            # owners missing from the jar are covered by class_refs above
            if owner not in index or not (consumer_is_target or in_targets(owner)):
                continue
            r = find_member(owner, name, desc, kind)
            key = f"{owner}.{name}{desc if kind != 'field' else ':' + desc}"
            if r == "missing":
                missing_members[key].add(cname)
            elif r.startswith("unverifiable"):
                unverifiable[key].add(cname)
        # abstract methods that this concrete class does not implement, across the target boundary:
        # inherited from a target type, or by a target class from a type elsewhere in the jar
        if not ci.is_abstract() and not ci.is_interface():
            supers = []
            todo = [ci.super] + list(ci.interfaces)
            seen = set()
            while todo:
                c = todo.pop()
                if not c or c in seen:
                    continue
                seen.add(c)
                si = info(c)
                if si is None:
                    continue
                supers.append(si)
                todo.append(si.super)
                todo.extend(si.interfaces)
            across = {s.name for s in supers if s.name in index and in_targets(s.name) != consumer_is_target}
            if across:
                implemented = {(n, d) for n, d, acc in ci.methods if not acc & 0x0400}
                for s in supers:
                    if not s.is_interface():
                        implemented |= {(n, d) for n, d, acc in s.methods if not acc & 0x0400}
                for s in supers:
                    if s.name not in across:
                        continue
                    for n, d, acc in s.methods:
                        if acc & 0x0400 and (n, d) not in implemented:
                            # default methods in other interfaces also count as implementations
                            if any((n, d) in {(m, dd) for m, dd, a2 in o.methods if not a2 & 0x0400} for o in supers):
                                continue
                            abstract_gaps[cname].add(f"{s.name}.{n}{d}")

    return {
        "jar": str(jar_path),
        "targets": targets,
        "missing_classes": {k: sorted(v) for k, v in sorted(missing_classes.items())},
        "missing_members": {k: sorted(v) for k, v in sorted(missing_members.items())},
        "abstract_gaps": {k: sorted(v) for k, v in sorted(abstract_gaps.items())},
        "unverifiable": {k: sorted(v) for k, v in sorted(unverifiable.items())},
        "jdk": jdk.source,
        "external_refs": {k: sorted(v)[:3] for k, v in sorted(external_refs.items())},
    }


def linkage_diff(new, base):
    """Keep only findings that are not already present in the baseline jar."""
    out = dict(new)
    for key in ("missing_classes", "missing_members", "abstract_gaps", "external_refs", "unverifiable"):
        out[key] = {k: v for k, v in new[key].items() if k not in base.get(key, {})}
    return out


def print_linkage(rep, title):
    print(f"== Linkage check: {title}")
    print(f"   jar: {rep['jar']}")
    t = rep["targets"]
    print(f"   targets: {', '.join(t[:4])}{f' ... ({len(t)} packages)' if len(t) > 4 else ''}")
    problems = 0
    for key, label in (("missing_classes", "Referenced classes that do not exist"),
                       ("missing_members", "Referenced methods/fields that do not exist"),
                       ("abstract_gaps", "Concrete classes missing abstract methods of a supertype")):
        items = rep[key]
        if items:
            problems += len(items)
            print(f"   {label}: {len(items)}")
            for k, v in list(items.items())[:40]:
                print(f"     - {k}")
                print(f"         used by {', '.join(v[:3])}{' ...' if len(v) > 3 else ''}")
            if len(items) > 40:
                print(f"     ... {len(items) - 40} more")
    if rep.get("unverifiable"):
        print(f"   Members that could not be verified (hierarchy leaves the jar and the JDK): {len(rep['unverifiable'])}")
        for k in list(rep["unverifiable"])[:10]:
            print(f"     - {k}")
    print(f"   JDK classes resolved from: {rep['jdk']}")
    if rep["external_refs"]:
        print(f"   Classes outside the jar and the JDK referenced by the targets: {len(rep['external_refs'])}"
              " (optional integrations are normal; new ones need review)")
        for k, v in list(rep["external_refs"].items())[:25]:
            print(f"     - {k}   (from {v[0]})")
    print(f"   RESULT: {'FAIL' if problems else 'PASS'} ({problems} binary-incompatibility findings)")
    return problems


# --------------------------------------------------------------------------------------------
# Diff
# --------------------------------------------------------------------------------------------

def jar_diff(a_path, b_path):
    a, b = zipfile.ZipFile(a_path), zipfile.ZipFile(b_path)
    an = {i.filename: i for i in a.infolist() if not i.filename.endswith("/")}
    bn = {i.filename: i for i in b.infolist() if not i.filename.endswith("/")}
    removed = sorted(set(an) - set(bn))
    added = sorted(set(bn) - set(an))
    changed = sorted(n for n in set(an) & set(bn) if a.read(n) != b.read(n))
    return {"removed": removed, "added": added, "changed": changed,
            "unchanged": len(set(an) & set(bn)) - len(changed)}


def summarise_paths(paths):
    c = defaultdict(int)
    for p in paths:
        c[package_of(p) + "/"] += 1
    return sorted(c.items())


# --------------------------------------------------------------------------------------------
# Plan: generate the Maven Shade reactor
# --------------------------------------------------------------------------------------------

POM_PARENT = """<?xml version="1.0" encoding="UTF-8"?>
<!-- GENERATED by tools/hzjar.py plan - do not edit, re-run bin/replace-dep.sh instead -->
<project xmlns="http://maven.apache.org/POM/4.0.0" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
         xsi:schemaLocation="http://maven.apache.org/POM/4.0.0 https://maven.apache.org/xsd/maven-4.0.0.xsd">
  <modelVersion>4.0.0</modelVersion>
  <groupId>local.hzrepack</groupId>
  <artifactId>repack-parent</artifactId>
  <version>1</version>
  <packaging>pom</packaging>

  <properties>
    <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>
    <hz.version>{hz_version}</hz.version>
    <shade.version>{shade_version}</shade.version>
  </properties>

  <repositories>
    <!-- the input Hazelcast jar, copied here by hzjar.py so that ~/.m2 is not touched -->
    <repository>
      <id>hzrepack-input</id>
      <url>{input_repo_url}</url>
    </repository>
  </repositories>

  <modules>
{modules}
  </modules>

  <build>
    <pluginManagement>
      <plugins>
        <plugin>
          <groupId>org.apache.maven.plugins</groupId>
          <artifactId>maven-shade-plugin</artifactId>
          <version>${{shade.version}}</version>
        </plugin>
        <plugin>
          <groupId>org.apache.maven.plugins</groupId>
          <artifactId>maven-jar-plugin</artifactId>
          <version>3.4.2</version>
          <configuration>
            <archive><addMavenDescriptor>false</addMavenDescriptor></archive>
          </configuration>
        </plugin>
        <plugin>
          <groupId>org.apache.maven.plugins</groupId>
          <artifactId>maven-dependency-plugin</artifactId>
          <version>3.8.1</version>
        </plugin>
      </plugins>
    </pluginManagement>
  </build>
</project>
"""

POM_RELOC = """<?xml version="1.0" encoding="UTF-8"?>
<!-- GENERATED by tools/hzjar.py plan.
     Stage 1: take the NEW version of the dependency (and nothing else) and relocate it exactly
     like the vendor did ({prefix_dots}). Hazelcast's own classes are not part of this module,
     so their bytecode is never rewritten. -->
<project xmlns="http://maven.apache.org/POM/4.0.0" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
         xsi:schemaLocation="http://maven.apache.org/POM/4.0.0 https://maven.apache.org/xsd/maven-4.0.0.xsd">
  <modelVersion>4.0.0</modelVersion>
  <parent>
    <groupId>local.hzrepack</groupId>
    <artifactId>repack-parent</artifactId>
    <version>1</version>
  </parent>
  <artifactId>{module}</artifactId>

  <dependencies>
{deps}
  </dependencies>

  <build>
    <plugins>
      <plugin>
        <groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-shade-plugin</artifactId>
        <executions>
          <execution>
            <phase>package</phase>
            <goals><goal>shade</goal></goals>
            <configuration>
              <createDependencyReducedPom>false</createDependencyReducedPom>
              <relocations>
{relocations}
              </relocations>
              <transformers>
                <transformer implementation="org.apache.maven.plugins.shade.resource.ServicesResourceTransformer"/>
{notice_transformers}
              </transformers>
              <filters>
                <filter>
                  <artifact>*:*</artifact>
                  <excludes>
                    <exclude>module-info.class</exclude>
                    <exclude>META-INF/versions/*/module-info.class</exclude>
{versioned_filter}
                    <exclude>META-INF/MANIFEST.MF</exclude>
                    <exclude>META-INF/*.SF</exclude>
                    <exclude>META-INF/*.DSA</exclude>
                    <exclude>META-INF/*.RSA</exclude>
                    <exclude>META-INF/*.EC</exclude>
                    <!-- same as the vendor build -->
                    <exclude>LICENSE</exclude>
                    <exclude>NOTICE</exclude>
                    <exclude>META-INF/LICENSE</exclude>
                    <exclude>META-INF/THIRD-PARTY.txt</exclude>
                    <exclude>META-INF/DEPENDENCIES</exclude>
                    <exclude>overview.html</exclude>
                  </excludes>
                </filter>
{extra_filters}
              </filters>
            </configuration>
          </execution>
        </executions>
      </plugin>
    </plugins>
  </build>
</project>
"""

POM_FINAL = """<?xml version="1.0" encoding="UTF-8"?>
<!-- GENERATED by tools/hzjar.py plan.
     Stage 2: merge the original Hazelcast jar (minus the entries of the replaced dependency
     versions) with the relocated new versions from stage 1. No relocation happens here,
     so every other entry of the vendor jar is copied byte for byte. The original manifest
     (OSGi headers, Multi-Release, Main-Class, Automatic-Module-Name) is kept. -->
<project xmlns="http://maven.apache.org/POM/4.0.0" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
         xsi:schemaLocation="http://maven.apache.org/POM/4.0.0 https://maven.apache.org/xsd/maven-4.0.0.xsd">
  <modelVersion>4.0.0</modelVersion>
  <parent>
    <groupId>local.hzrepack</groupId>
    <artifactId>repack-parent</artifactId>
    <version>1</version>
  </parent>
  <artifactId>repackaged</artifactId>

  <dependencies>
    <dependency>
      <groupId>local.hzrepack.input</groupId>
      <artifactId>hazelcast-enterprise</artifactId>
      <version>${{hz.version}}</version>
    </dependency>
{reloc_deps}
  </dependencies>

  <build>
    <plugins>
      <plugin>
        <groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-jar-plugin</artifactId>
        <configuration>
          <skipIfEmpty>false</skipIfEmpty>
        </configuration>
      </plugin>
      <plugin>
        <groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-shade-plugin</artifactId>
        <executions>
          <execution>
            <phase>package</phase>
            <goals><goal>shade</goal></goals>
            <configuration>
              <createDependencyReducedPom>false</createDependencyReducedPom>
              <finalName>{final_name}</finalName>
              <!-- no resource transformers: vendor files are copied verbatim. The replaced library's
                   own META-INF/services files were excluded from the vendor jar above and come
                   from stage 1, already relocated. -->
              <filters>
                <filter>
                  <!-- this module's own (empty) jar must not contribute a manifest: the vendor's
                       META-INF/MANIFEST.MF (OSGi headers, Multi-Release, Main-Class,
                       Automatic-Module-Name) is the first one shade sees and is kept verbatim -->
                  <artifact>local.hzrepack:repackaged</artifact>
                  <excludes><exclude>META-INF/MANIFEST.MF</exclude></excludes>
                </filter>
                <filter>
                  <artifact>local.hzrepack.input:hazelcast-enterprise</artifact>
                  <excludes>
                    <!-- a signature cannot survive repackaging: drop it rather than ship an invalid one -->
                    <exclude>META-INF/*.SF</exclude>
                    <exclude>META-INF/*.DSA</exclude>
                    <exclude>META-INF/*.RSA</exclude>
                    <exclude>META-INF/*.EC</exclude>
{excludes}
                  </excludes>
                </filter>
              </filters>
            </configuration>
          </execution>
        </executions>
      </plugin>
    </plugins>
  </build>
</project>
"""


def vendor_relocation_rules(hz, prefix, extra_roots, bundled_roots=()):
    """Reconstruct the relocation patterns the vendor used under `prefix`.

    Patterns are package roots cut at three segments (com.ctc.wstx, com.fasterxml.jackson,
    org.snakeyaml.engine, org.json ...): shade also rewrites string constants that start with a
    pattern (property names such as "com.ctc.wstx.normalizeLFs", Jackson's PackageVersion group id),
    so patterns that are too fine leave such strings unrelocated.
    Sub-packages that the vendor's relocated classes still reference *unrelocated* (Hazelcast keeps
    com.fasterxml.jackson.annotation public so users can annotate their own classes) become excludes.
    bundled_roots: package roots of every library bundled under `prefix`. The legacy com.hazelcast prefix also
    holds Hazelcast's own classes, so there they tell the libraries apart; all of them are needed, not just
    the replaced ones, because libraries refer to each other (woodstox to stax2, everit to org.json).
    Returns (roots, {root: [excluded sub-package path, ...]}).
    """
    if prefix == "com/hazelcast/":
        extra_roots = list(extra_roots) + list(bundled_roots)
    pkgs = set()
    relocated = []
    requested_roots = tuple("/".join(r.split("/")[:3]) + "/" for roots in extra_roots for r in roots)
    for n in hz.classes(include_versioned=True):
        m = VERSIONED.match(n)
        p = m.group(2) if m else n
        if p.startswith(prefix):
            original = p[len(prefix):]
            # In older jars this prefix also contains Hazelcast's own implementation.
            if prefix == "com/hazelcast/" and not original.startswith(requested_roots):
                continue
            pkgs.add(package_of(original))
            if not m:
                relocated.append(n)
    fine = set(package_roots(p for p in pkgs if p))
    for nr in extra_roots:
        fine.update(nr)
    coarse = package_roots("/".join(r.split("/")[:3]) for r in fine if r.count("/") >= 1)
    excl = defaultdict(set)
    for n in relocated:
        ci = hz.parse(n)
        refs = set(ci.class_refs) | {o for _, o, _, _ in ci.member_refs}
        for ref in refs:
            for r in coarse:
                if ref.startswith(r + "/"):
                    excl[r].add(package_of(ref)[len(r) + 1:])
    # keep the shortest excluded sub-packages only
    return coarse, {r: package_roots(e for e in v if e) for r, v in excl.items()}


def x(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def plan(jar_path, specs, out_dir, final_name, shade_version, extra_relocations=()):
    """specs: list of 'groupId:artifactId:newVersion[@relocation.prefix]'."""
    rep = analyse(jar_path)
    hz = Jar(jar_path)
    hz_version = rep["hazelcast_version"]
    out_dir = Path(out_dir)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    # input jar in a private file repository
    rel = artifact_path("local.hzrepack.input", "hazelcast-enterprise", hz_version)
    dst = out_dir / "input-repo" / rel
    dst.parent.mkdir(parents=True)
    dst.write_bytes(Path(jar_path).read_bytes())
    (dst.parent / f"hazelcast-enterprise-{hz_version}.pom").write_text(
        f"""<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>
<groupId>local.hzrepack.input</groupId><artifactId>hazelcast-enterprise</artifactId><version>{hz_version}</version>
<description>copy of {x(str(jar_path))}</description></project>\n""")

    # group replacements per relocation prefix (one stage-1 module per prefix)
    per_prefix = defaultdict(list)
    excludes = []
    replaced = []
    warnings = []
    for spec in specs:
        loc_filter = None
        if "@" in spec:
            spec, loc_filter = spec.split("@", 1)
            loc_filter = loc_filter.strip(".").replace(".", "/") + "/"
        parts = spec.split(":")
        if len(parts) != 3:
            raise SystemExit(f"bad spec '{spec}', expected groupId:artifactId:newVersion[@prefix]")
        g, a, nv = parts
        cur = next((d for d in rep["dependencies"] if d["g"] == g and d["a"] == a), None)
        if not cur or not cur["locations"]:
            raise SystemExit(f"{g}:{a} is not bundled in {jar_path} (see bin/list-deps.sh)")
        locs = [l for l in cur["locations"] if loc_filter is None or l["prefix"] == loc_filter]
        if not locs:
            raise SystemExit(f"{g}:{a} is not bundled under {loc_filter}; locations: "
                             + ", ".join(l["prefix"] for l in cur["locations"]))
        new_jar = Jar(fetch(g, a, nv))
        license_files = [n for n in new_jar.names if re.match(r"^META-INF/[^/]*(LICENSE|NOTICE)[^/]*$", n)
                         and n not in ("META-INF/LICENSE",)]
        new_roots = package_roots(package_of(n) for n in new_jar.classes())
        old_v = cur["version"]
        for loc in locs:
            if loc["prefix"] == "":
                raise SystemExit(f"{g}:{a} is not relocated in the vendor jar; replacing it is out of scope for this tool")
            stale = unclaimed_classes(hz, rep, loc)
            if stale:
                exact = loc.get("api_match") == 1.0 or (loc.get("fingerprint") or {}).get("score") == 1.0
                if not exact:
                    raise SystemExit(f"{len(stale)} classes in the packages of {g}:{a} under {loc['prefix']} do not belong to "
                                     "the version identified, and would stay in the new jar next to the replacement "
                                     f"(is Maven Central reachable to fingerprint the version?), e.g. {stale[0]}")
                # the version is certain, so these are not the library's (Hazelcast adds its own to jvector)
                warnings.append(f"{len(stale)} classes in the packages of {g}:{a} are not part of that library "
                                f"and are kept, e.g. {stale[0]}")
            per_prefix[loc["prefix"]].append((g, a, nv, new_roots))
            excludes.extend(loc["entries"])
            excludes.append(f"META-INF/maven/{g}/{a}/**")
            for d in rep["dependencies"]:
                if d.get("embedded_in") == f"{g}:{a}":
                    excludes.append(f"META-INF/maven/{d['g']}/{d['a']}/**")
            for rel_svc in loc["services"]:
                excludes.append(f"META-INF/services/{rel_svc}")
            loc_old = old_v
            fp = loc.get("fingerprint")
            if fp and loc.get("api_match", 1) < 0.98 and len(fp["versions"]) == 1:
                loc_old = fp["versions"][0]
            replaced.append({"g": g, "a": a, "old": loc_old, "new": nv, "prefix": loc["prefix"],
                             "license_files": license_files,
                             "removed_entries": len(loc["entries"]), "new_roots": new_roots,
                             "old_roots": loc["roots"]})
        if len(cur["locations"]) > len(locs):
            warnings.append(f"{g}:{a} is bundled at {len(cur['locations'])} locations and only "
                            f"{', '.join(l['prefix'] for l in locs)} is replaced; the single "
                            f"META-INF/maven/{g}/{a}/pom.properties will now say {nv} although the other "
                            "copy keeps its old version")
        # new transitive dependencies are NOT bundled automatically
        bundled = {f"{d['g']}:{d['a']}" for d in rep["dependencies"]}
        new_deps = set(pom_dependencies(g, a, nv)) - set(pom_dependencies(g, a, old_v) if old_v else [])
        for nd in sorted(new_deps):
            if nd not in bundled:
                warnings.append(f"{g}:{a}:{nv} declares a NEW dependency {nd} that is not bundled; "
                                "classes that need it will fail at runtime unless it is added")

    modules = []
    reloc_deps = []
    notice_paths = set()
    vendor_manifest = hz.read("META-INF/MANIFEST.MF").replace(b"\r\n", b"\n").split(b"\n\n", 1)[0]
    multi_release = b"\nmulti-release: true\n" in b"\n" + vendor_manifest.lower() + b"\n"
    versioned_filter = "" if multi_release else "                    <exclude>META-INF/versions/**</exclude>"
    for i, (prefix, items) in enumerate(sorted(per_prefix.items())):
        module = f"relocated-{i + 1}"
        modules.append(module)
        bundled_roots = [l["roots"] for d in rep["dependencies"] if not d["g"].startswith("com.hazelcast")
                         for l in d["locations"] if l["prefix"] == prefix]
        roots, excl = vendor_relocation_rules(hz, prefix, [nr for _, _, _, nr in items], bundled_roots)
        relocs = []
        for r in roots:
            ex = "".join(f"<exclude>{(r + '/' + e).replace('/', '.')}.*</exclude>" for e in excl.get(r, []))
            relocs.append(f"                <relocation><pattern>{r.replace('/', '.')}</pattern>"
                          f"<shadedPattern>{(prefix + r).replace('/', '.')}</shadedPattern>"
                          + (f"<excludes>{ex}</excludes>" if ex else "") + "</relocation>")
        # maven-shade-plugin does not relocate multi-release entries (MSHADE-406). Hazelcast's own
        # build works around it with rawString relocations (hazelcast-parent/pom.xml); do the same.
        for r in roots:
            neg = "".join(f"(?!/{re.escape(e)}/)" for e in excl.get(r, []))
            relocs.append(f"                <relocation><pattern>(?&lt;=META-INF/versions/\\d{{1,2}}/){r}{neg}(?=/)</pattern>"
                          f"<shadedPattern>{prefix}{r}</shadedPattern><rawString>true</rawString></relocation>")
        relocs = "\n".join(relocs)

        # Service files: keep only those the vendor kept (relocated). Hazelcast deliberately drops e.g.
        # META-INF/services/javax.xml.stream.* from woodstox so it never becomes the JVM-wide StAX provider.
        mdir = out_dir / module
        mdir.mkdir()
        svc_filters = []
        notice_transformers = []
        for g, a, nv, _ in items:
            dep = Jar(fetch(g, a, nv, quiet=True))
            dropped = []
            for n in dep.names:
                if not n.startswith("META-INF/services/") or n.endswith("/"):
                    continue
                svc = n[len("META-INF/services/"):]
                rel = svc
                for r in roots:
                    rd = r.replace("/", ".")
                    if svc.startswith(rd + ".") and not any(svc.startswith(rd + "." + e.replace("/", ".") + ".")
                                                            for e in excl.get(r, [])):
                        rel = prefix.replace("/", ".") + svc
                        break
                if "META-INF/services/" + rel not in hz.nameset:
                    dropped.append(n)
            if dropped:
                warnings.append(f"{g}:{a}:{nv}: not bundling service files the vendor jar does not carry: "
                                + ", ".join(d.split("/")[-1] for d in dropped))
            # Keep distinct upstream notices that would collide with files in the vendor JAR.
            for n in dep.names:
                if not re.fullmatch(r"META-INF/[^/]*(?:LICENSE|NOTICE)[^/]*", n) or n not in hz.nameset:
                    continue
                data = dep.read(n)
                if data == hz.read(n):
                    continue
                path = f"META-INF/repackaged-notices/{g}/{a}/{nv}/{n.rsplit('/', 1)[-1]}"
                source = mdir / path
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_bytes(data)
                notice_paths.add(path)
                dropped.append(n)
                notice_transformers.append(
                    '                <transformer implementation="org.apache.maven.plugins.shade.resource.IncludeResourceTransformer">'
                    f"<resource>{x(path)}</resource><file>${{project.basedir}}/{x(path)}</file></transformer>")
            if dropped:
                ag, aa = ALIASES.get((g, a), (g, a))
                svc_filters.append(
                    f"                <filter><artifact>{ag}:{aa}</artifact><excludes>"
                    + "".join(f"<exclude>{d}</exclude>" for d in dropped) + "</excludes></filter>")
        for extra in extra_relocations:
            pat, sh = extra.split("=")
            relocs += f"\n                <relocation><pattern>{pat}</pattern><shadedPattern>{sh}</shadedPattern></relocation>"
        deps = "\n".join(
            f"""    <dependency>
      <groupId>{ALIASES.get((g, a), (g, a))[0]}</groupId><artifactId>{ALIASES.get((g, a), (g, a))[1]}</artifactId><version>{nv}</version>
      <exclusions><exclusion><groupId>*</groupId><artifactId>*</artifactId></exclusion></exclusions>
    </dependency>""" for g, a, nv, _ in items)
        (mdir / "pom.xml").write_text(POM_RELOC.format(module=module, deps=deps, relocations=relocs,
                                                       extra_filters="\n".join(svc_filters),
                                                       notice_transformers="\n".join(notice_transformers),
                                                       versioned_filter=versioned_filter,
                                                       prefix_dots=prefix.replace("/", ".").rstrip(".")))
        reloc_deps.append(f"""    <dependency>
      <groupId>local.hzrepack</groupId><artifactId>{module}</artifactId><version>1</version>
      <exclusions><exclusion><groupId>*</groupId><artifactId>*</artifactId></exclusion></exclusions>
    </dependency>""")

    modules.append("repackaged")
    fdir = out_dir / "repackaged"
    fdir.mkdir()
    excl = "\n".join(f"                    <exclude>{x(e)}</exclude>" for e in sorted(set(excludes)))
    (fdir / "pom.xml").write_text(POM_FINAL.format(reloc_deps="\n".join(reloc_deps), excludes=excl,
                                                   final_name=final_name))
    (out_dir / "pom.xml").write_text(POM_PARENT.format(
        hz_version=hz_version, shade_version=shade_version,
        input_repo_url=(out_dir / "input-repo").resolve().as_uri(),
        modules="\n".join(f"    <module>{m}</module>" for m in modules)))

    targets = sorted({r["prefix"] + root + "/" for r in replaced for root in (r["new_roots"] + r["old_roots"])})
    allowed = set(targets) | {"META-INF/MANIFEST.MF"}
    allowed.update(notice_paths)
    for r in replaced:
        allowed.add(f"META-INF/maven/{r['g']}/{r['a']}/")
        allowed.update(r["license_files"])
        for root in r["new_roots"] + r["old_roots"]:
            allowed.add("META-INF/services/" + (r["prefix"] + root).replace("/", "."))
        # nested libraries embedded by the replaced one (e.g. woodstox embeds msv/isorelax)
        for d in rep["dependencies"]:
            if d.get("embedded_in") == f"{r['g']}:{r['a']}":
                allowed.add(f"META-INF/maven/{d['g']}/{d['a']}/")
    manifest = {"input_jar": str(jar_path), "hazelcast_version": hz_version, "replaced": replaced,
                "linkage_targets": targets, "diff_allowed": sorted(allowed), "warnings": warnings,
                "output": str(fdir / "target" / f"{final_name}.jar")}
    (out_dir / "plan.json").write_text(json.dumps(manifest, indent=2))
    return manifest


# --------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(prog="hzjar", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="list bundled dependencies")
    p.add_argument("jar")
    p.add_argument("--json", help="also write the full analysis as JSON to this file")
    p.add_argument("--fingerprint", action="store_true",
                   help="identify versions by API fingerprint when the declared one does not match (downloads candidates)")

    p = sub.add_parser("plan", help="generate the Maven Shade reactor for a replacement")
    p.add_argument("jar")
    p.add_argument("specs", nargs="+", help="groupId:artifactId:newVersion[@relocation.prefix]")
    p.add_argument("--out", required=True)
    p.add_argument("--final-name", required=True)
    p.add_argument("--shade-version", default="3.6.2")
    p.add_argument("--relocation", action="append", default=[], help="extra pattern=shadedPattern")

    p = sub.add_parser("linkage", help="static binary compatibility check")
    p.add_argument("jar")
    p.add_argument("--target", action="append", required=True,
                   help="class path prefix of the replaced library, e.g. com/hazelcast/shaded/org/json/")
    p.add_argument("--baseline", help="original jar: only report findings that are new")
    p.add_argument("--json")

    p = sub.add_parser("diff", help="compare two jars")
    p.add_argument("original")
    p.add_argument("repackaged")
    p.add_argument("--allowed", action="append", default=[],
                   help="path prefixes that are expected to change; anything else changing is an error")
    p.add_argument("--json", help="also write the entry lists to this file")

    args = ap.parse_args()
    if args.cmd == "list":
        rep = analyse(args.jar, do_fingerprint=args.fingerprint)
        print_report(rep)
        if args.json:
            Path(args.json).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json).write_text(json.dumps(rep, indent=2))
    elif args.cmd == "plan":
        m = plan(args.jar, args.specs, args.out, args.final_name, args.shade_version, args.relocation)
        print(json.dumps(m, indent=2))
    elif args.cmd == "linkage":
        rep = linkage(args.jar, args.target)
        title = "absolute"
        if args.baseline:
            base = linkage(args.baseline, args.target)
            rep = linkage_diff(rep, base)
            title = "new findings compared with the original jar"
        problems = print_linkage(rep, title)
        if args.json:
            Path(args.json).write_text(json.dumps(rep, indent=2))
        sys.exit(1 if problems else 0)
    elif args.cmd == "diff":
        d = jar_diff(args.original, args.repackaged)
        if args.json:
            Path(args.json).write_text(json.dumps(d, indent=2))
        print(f"== Jar diff\n   unchanged entries: {d['unchanged']}")
        for key in ("removed", "added", "changed"):
            print(f"   {key}: {len(d[key])}")
            for k, v in summarise_paths(d[key]):
                print(f"     {v:6d}  {k}")
        def norm(n):
            m = VERSIONED.match(n)
            return m.group(2) if m else n
        unexpected = [n for key in ("removed", "added", "changed") for n in d[key]
                      if not any(norm(n).startswith(a) for a in args.allowed)]
        if args.allowed:
            if unexpected:
                print(f"   UNEXPECTED changes outside the replaced libraries: {len(unexpected)}")
                for n in unexpected[:50]:
                    print(f"     - {n}")
                sys.exit(1)
            print("   OK: only the replaced libraries (and their metadata) changed")


if __name__ == "__main__":
    main()
