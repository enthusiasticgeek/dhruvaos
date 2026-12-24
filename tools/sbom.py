#!/usr/bin/env python3
"""Software bill of materials for a DhruvaOS build: SPDX 2.3, JSON (2026-12-24).

Lists what a product built on DhruvaOS ships and what built it:
  - the kernel image (build/dhruva.elf, build/dhruva_real_hw.img) and
    stage0, with SHA-256 checksums of the built files;
  - every vendored kosh package (vendor/<name>): version and license from its
    vani.toml, the registry's published checksum (kosh-index), its source
    repository -- and the build refuses if the vendored copy has drifted
    from that repository (tools/vendor_sync.py --check);
  - libgcc, linked into the image (GCC runtime library exception);
  - the WiFi firmware the board loads from the SD card (Realtek, from
    linux-firmware);
  - the build tools: vanic (with its git commit), LLVM llc, arm-none-eabi-gcc.

Why: the EU Cyber Resilience Act requires an SBOM and vulnerability
handling for products with digital elements sold in the EU from December
2027; a startup shipping a DhruvaOS product needs this file.

  python3 tools/sbom.py                 # write build/dhruvaos.spdx.json
  python3 tools/sbom.py --check FILE    # validate an SBOM's structure
"""
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build")
VENDOR = os.path.join(ROOT, "vendor")
KOSH_INDEX = os.environ.get("KOSH_INDEX", os.path.expanduser("~/source/kosh-index/index"))
COMPILER = os.environ.get("VANI_COMPILER_REPO", os.path.expanduser("~/source/vani-compiler"))
FW_CACHE = os.path.expanduser("~/wifi-firmware/rtl8192cufw_TMSC.bin")
GH = "https://github.com/enthusiasticgeek"


def run(*cmd, cwd=None):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, timeout=60).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 16), b""):
            h.update(b)
    return h.hexdigest()


def toml_field(path, key):
    m = re.search(r'^%s\s*=\s*"([^"]*)"' % key, open(path).read(), re.M)
    return m.group(1) if m else None


def spdx_id(s):
    return "SPDXRef-" + re.sub(r"[^A-Za-z0-9.-]", "-", s)


def registry_cksum(name, version):
    p = os.path.join(KOSH_INDEX, name + ".json")
    if not os.path.exists(p):
        return None
    for line in open(p):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("version") == version and not e.get("yanked"):
            return e.get("cksum")
    return None


def build():
    commit = run("git", "rev-parse", "HEAD", cwd=ROOT) or "unknown"
    dirty = bool(run("git", "status", "--porcelain", "--untracked-files=no", cwd=ROOT))
    version = run("git", "describe", "--always", "--dirty", cwd=ROOT) or commit[:12]
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    pkgs, rels = [], []

    # the kernel and stage0
    elf = os.path.join(BUILD, "dhruva.elf")
    if not os.path.exists(elf):
        sys.exit("sbom: no build/dhruva.elf -- build first")
    kfiles = ["dhruva.elf"]
    img = os.path.join(BUILD, "dhruva_real_hw.img")   # made from the ELF by the deploy / suite tools
    if os.path.exists(img) and os.path.getmtime(img) >= os.path.getmtime(elf):
        kfiles.append("dhruva_real_hw.img")
    kern = {
        "SPDXID": "SPDXRef-DhruvaOS-kernel", "name": "DhruvaOS kernel", "versionInfo": version,
        "supplier": "Organization: DhruvaOS", "downloadLocation": f"git+{GH}/dhruvaos@{commit}",
        "filesAnalyzed": False, "licenseDeclared": "Apache-2.0", "licenseConcluded": "Apache-2.0",
        "copyrightText": "NOASSERTION", "primaryPackagePurpose": "OPERATING-SYSTEM",
        "checksums": [{"algorithm": "SHA256", "checksumValue": sha256(os.path.join(BUILD, kfiles[0]))}],
        "comment": "built files: " + ", ".join(f"{f} sha256 {sha256(os.path.join(BUILD, f))}" for f in kfiles)
                   + ("; built from a tree with uncommitted changes" if dirty else ""),
    }
    pkgs.append(kern)
    rels.append({"spdxElementId": "SPDXRef-DOCUMENT", "relationshipType": "DESCRIBES", "relatedSpdxElement": kern["SPDXID"]})
    for s0 in ("stage0.elf", "stage0.bin"):
        p = os.path.join(BUILD, s0)
        if os.path.exists(p):
            pkgs.append({
                "SPDXID": "SPDXRef-DhruvaOS-stage0", "name": "DhruvaOS stage0 boot loader", "versionInfo": version,
                "supplier": "Organization: DhruvaOS", "downloadLocation": f"git+{GH}/dhruvaos@{commit}",
                "filesAnalyzed": False, "licenseDeclared": "Apache-2.0", "licenseConcluded": "Apache-2.0",
                "copyrightText": "NOASSERTION", "primaryPackagePurpose": "FIRMWARE",
                "checksums": [{"algorithm": "SHA256", "checksumValue": sha256(p)}]})
            rels.append({"spdxElementId": "SPDXRef-DOCUMENT", "relationshipType": "DESCRIBES", "relatedSpdxElement": "SPDXRef-DhruvaOS-stage0"})
            break

    # vendored kosh packages: identical to their repos, or no SBOM
    drift = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "vendor_sync.py"), "--check"],
                           capture_output=True, text=True)
    if drift.returncode != 0:
        sys.exit("sbom: vendor/ differs from the kosh package repos -- the SBOM would lie:\n" + drift.stdout + drift.stderr)
    for name in sorted(os.listdir(VENDOR)):
        toml = os.path.join(VENDOR, name, "vani.toml")
        if not os.path.exists(toml):
            continue
        ver = toml_field(toml, "version") or "NOASSERTION"
        lic = toml_field(toml, "license") or "NOASSERTION"
        repo = "vani-" + name.replace("_", "-")
        ck = registry_cksum(toml_field(toml, "name") or name, ver)
        p = {
            "SPDXID": spdx_id("kosh-" + name), "name": toml_field(toml, "name") or name, "versionInfo": ver,
            "supplier": "Organization: kosh registry (enthusiasticgeek)",
            "downloadLocation": f"git+{GH}/{repo}",
            "homepage": f"{GH}/{repo}", "filesAnalyzed": False,
            "licenseDeclared": lic, "licenseConcluded": lic, "copyrightText": "NOASSERTION",
            "primaryPackagePurpose": "LIBRARY", "summary": (toml_field(toml, "description") or "")[:200],
            "externalRefs": [{"referenceCategory": "PACKAGE-MANAGER", "referenceType": "purl",
                              "referenceLocator": f"pkg:github/enthusiasticgeek/{repo}@{ver}"}],
        }
        if ck:
            p["checksums"] = [{"algorithm": "SHA256", "checksumValue": ck}]
            p["comment"] = f"checksum: the kosh registry's published tarball for {name} {ver} (kosh-index)"
        else:
            p["comment"] = "not found in the local kosh-index: checksum unavailable"
        pkgs.append(p)
        rels.append({"spdxElementId": kern["SPDXID"], "relationshipType": "CONTAINS", "relatedSpdxElement": p["SPDXID"]})

    # libgcc (linked in), the WiFi firmware (loaded at run time)
    gcc_v = (run("arm-none-eabi-gcc", "-dumpfullversion") or run("arm-none-eabi-gcc", "-dumpversion") or "NOASSERTION")
    pkgs.append({
        "SPDXID": "SPDXRef-libgcc", "name": "libgcc (arm-none-eabi)", "versionInfo": gcc_v,
        "supplier": "Organization: GNU Project", "downloadLocation": "https://gcc.gnu.org/",
        "filesAnalyzed": False, "licenseDeclared": "GPL-3.0-or-later WITH GCC-exception-3.1",
        "licenseConcluded": "GPL-3.0-or-later WITH GCC-exception-3.1", "copyrightText": "NOASSERTION",
        "primaryPackagePurpose": "LIBRARY",
        "comment": "compiler support routines (e.g. integer division) linked into the kernel image (-lgcc)"})
    rels.append({"spdxElementId": "SPDXRef-libgcc", "relationshipType": "STATIC_LINK", "relatedSpdxElement": kern["SPDXID"]})
    fw = {
        "SPDXID": "SPDXRef-rtl8192cufw-TMSC", "name": "rtl8192cufw_TMSC.bin (Realtek RTL8188CU/RTL8192CU WiFi firmware)",
        "versionInfo": "NOASSERTION", "supplier": "Organization: Realtek Semiconductor Corp.",
        "downloadLocation": "https://gitlab.com/kernel-firmware/linux-firmware/-/raw/main/rtlwifi/rtl8192cufw_TMSC.bin",
        "filesAnalyzed": False, "licenseDeclared": "LicenseRef-Realtek-rtlwifi-firmware",
        "licenseConcluded": "LicenseRef-Realtek-rtlwifi-firmware", "copyrightText": "NOASSERTION",
        "primaryPackagePurpose": "FIRMWARE",
        "comment": "not in the kernel image: fetched by fetch_wifi_firmware.sh, stored on the SD card, loaded into the dongle at run time"}
    if os.path.exists(FW_CACHE):
        fw["checksums"] = [{"algorithm": "SHA256", "checksumValue": sha256(FW_CACHE)}]
    pkgs.append(fw)
    rels.append({"spdxElementId": fw["SPDXID"], "relationshipType": "RUNTIME_DEPENDENCY_OF", "relatedSpdxElement": kern["SPDXID"]})

    # build tools
    vanic_v = run("vanic", "--version") or "NOASSERTION"
    vanic_c = run("git", "rev-parse", "HEAD", cwd=COMPILER) if os.path.isdir(COMPILER) else ""
    tools = [
        ("SPDXRef-vanic", "vanic (vāṇी compiler)", vanic_v.split()[-1] if vanic_v != "NOASSERTION" else vanic_v,
         f"git+{GH}/vani-compiler" + (f"@{vanic_c}" if vanic_c else ""), "Apache-2.0", "Organization: vani-compiler"),
        ("SPDXRef-llvm-llc", "LLVM llc", (re.search(r"version ([0-9.]+)", run("llc", "--version")) or [None, "NOASSERTION"])[1],
         "https://llvm.org/", "Apache-2.0 WITH LLVM-exception", "Organization: LLVM Project"),
        ("SPDXRef-arm-none-eabi-gcc", "arm-none-eabi-gcc (assembler, linker driver)", gcc_v,
         "https://gcc.gnu.org/", "GPL-3.0-or-later", "Organization: GNU Project"),
    ]
    for sid, name, ver, loc, lic, sup in tools:
        pkgs.append({"SPDXID": sid, "name": name, "versionInfo": ver, "supplier": sup, "downloadLocation": loc,
                     "filesAnalyzed": False, "licenseDeclared": lic, "licenseConcluded": "NOASSERTION",
                     "copyrightText": "NOASSERTION", "primaryPackagePurpose": "APPLICATION"})
        rels.append({"spdxElementId": sid, "relationshipType": "BUILD_TOOL_OF", "relatedSpdxElement": kern["SPDXID"]})

    doc = {
        "spdxVersion": "SPDX-2.3", "dataLicense": "CC0-1.0", "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"DhruvaOS-{version}",
        "documentNamespace": f"{GH}/dhruvaos/spdx/{version}-{uuid.uuid5(uuid.NAMESPACE_URL, commit + now)}",
        "creationInfo": {"created": now, "creators": ["Tool: dhruvaos tools/sbom.py", "Organization: DhruvaOS"],
                         "licenseListVersion": "3.25"},
        "hasExtractedLicensingInfos": [{
            "licenseId": "LicenseRef-Realtek-rtlwifi-firmware", "name": "Realtek rtlwifi firmware licence",
            "extractedText": "Redistribution in binary form permitted under the terms in linux-firmware's "
                             "LICENCE.rtlwifi_firmware.txt; no reverse engineering or modification.",
            "seeAlsos": ["https://gitlab.com/kernel-firmware/linux-firmware/-/blob/main/LICENCE.rtlwifi_firmware.txt"]}],
        "packages": pkgs, "relationships": rels,
    }
    return doc


def check(doc):
    """structure check: the SPDX 2.3 required fields, unique ids, resolvable references"""
    errs = []
    for k in ("spdxVersion", "dataLicense", "SPDXID", "name", "documentNamespace", "creationInfo"):
        if k not in doc:
            errs.append("document: missing " + k)
    if doc.get("spdxVersion") != "SPDX-2.3":
        errs.append("spdxVersion is not SPDX-2.3")
    ids = {"SPDXRef-DOCUMENT"}
    for p in doc.get("packages", []):
        for k in ("SPDXID", "name", "downloadLocation"):
            if k not in p:
                errs.append(f"package {p.get('name')}: missing {k}")
        if p.get("SPDXID") in ids:
            errs.append("duplicate SPDXID " + str(p.get("SPDXID")))
        ids.add(p.get("SPDXID"))
        if not re.fullmatch(r"SPDXRef-[A-Za-z0-9.-]+", p.get("SPDXID", "")):
            errs.append("bad SPDXID " + str(p.get("SPDXID")))
        for c in p.get("checksums", []):
            if c.get("algorithm") == "SHA256" and not re.fullmatch(r"[0-9a-f]{64}", c.get("checksumValue", "")):
                errs.append(f"package {p.get('name')}: bad SHA256")
    for r in doc.get("relationships", []):
        for k in ("spdxElementId", "relatedSpdxElement"):
            if r.get(k) not in ids:
                errs.append(f"relationship refers to unknown {r.get(k)}")
    if not any(r.get("relationshipType") == "DESCRIBES" for r in doc.get("relationships", [])):
        errs.append("nothing is DESCRIBED by the document")
    return errs


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--check":
        errs = check(json.load(open(sys.argv[2])))
        print("\n".join(errs) if errs else "sbom: structure OK")
        return 1 if errs else 0
    doc = build()
    errs = check(doc)
    if errs:
        sys.exit("sbom: " + "; ".join(errs))
    out = os.path.join(BUILD, "dhruvaos.spdx.json")
    with open(out, "w") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
        f.write("\n")
    n_k = sum(1 for p in doc["packages"] if p["SPDXID"].startswith("SPDXRef-kosh-"))
    print(f"sbom: {out} -- {len(doc['packages'])} packages ({n_k} kosh), {len(doc['relationships'])} relationships (SPDX 2.3)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
