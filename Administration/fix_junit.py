#!/usr/bin/env python3
"""
Make IntelliJ projects self-contained with respect to JUnit.

For every .iml file under the given root that references JUnit (or every .iml
with --all), this script:
  1. keeps ONE shared copy of the JUnit jars in <root>/lib/
  2. writes <project>/.idea/libraries/<LibName>.xml (a PROJECT-level library
     pointing at the shared jars with a relative path, e.g.
     $PROJECT_DIR$/../../lib/junit-4.13.2.jar)
  3. rewrites the .iml so its only JUnit dependency is that project library,
     replacing application-level references (level="application") and
     module-libraries that point at $MAVEN_REPOSITORY$.

Projects must stay inside the repo (they are only distributed via a full clone).
Pass the repo root as <root>. Stale per-project copies of the jars made by earlier
versions of this script are deleted. The script is idempotent. Use --dry-run first.

Examples:
  python3 Administration/fix_junit.py --dry-run .
  python3 Administration/fix_junit.py .                        # CSSE 220, JUnit 4
  python3 Administration/fix_junit.py --junit 5 --all <root>   # CSSE 230, JUnit 5
"""
import argparse
import os
import re
import shutil
import sys
import urllib.request

PROFILES = {
    "4": {
        "lib_name": "JUnit4",
        "jars": [
            ("junit", "junit", "4.13.2"),
            ("org.hamcrest", "hamcrest-core", "1.3"),
        ],
    },
    "5": {
        "lib_name": "JUnit5",
        "jars": [
            ("org.junit.jupiter", "junit-jupiter-api", "5.10.2"),
            ("org.junit.jupiter", "junit-jupiter-params", "5.10.2"),
            ("org.junit.jupiter", "junit-jupiter-engine", "5.10.2"),
            ("org.junit.platform", "junit-platform-commons", "1.10.2"),
            ("org.junit.platform", "junit-platform-engine", "1.10.2"),
            ("org.opentest4j", "opentest4j", "1.3.0"),
            ("org.apiguardian", "apiguardian-api", "1.1.2"),
        ],
    },
}

CENTRAL = "https://repo1.maven.org/maven2"
SKIP_DIRS = {".git", "out", "node_modules", "lib"}


def local_m2_dirs():
    dirs = []
    env = os.environ.get("M2_REPO")
    if env:
        dirs.append(env)
    dirs.append(os.path.expanduser("~/.m2/repository"))
    base = "/mnt/c/Users"  # WSL: Windows profiles
    if os.path.isdir(base):
        for u in os.listdir(base):
            dirs.append(os.path.join(base, u, ".m2", "repository"))
    return [d for d in dirs if os.path.isdir(d)]


def fetch_jar(group, artifact, version, cache_dir):
    """Return a local path to the jar: ~/.m2 first, else download from Maven Central."""
    rel = f"{group.replace('.', '/')}/{artifact}/{version}/{artifact}-{version}.jar"
    for m2 in local_m2_dirs():
        p = os.path.join(m2, rel)
        if os.path.isfile(p):
            return p
    dest = os.path.join(cache_dir, os.path.basename(rel))
    if not os.path.isfile(dest):
        os.makedirs(cache_dir, exist_ok=True)
        print(f"  downloading {rel}")
        urllib.request.urlretrieve(f"{CENTRAL}/{rel}", dest)
    return dest


# <orderEntry type="module-library" ...> ... </orderEntry> that defines a JUnit* library
MODULE_LIB_RE = re.compile(
    r'[ \t]*<orderEntry type="module-library"[^>]*>\s*<library name="JUnit[^"]*"[^>]*>.*?</orderEntry>[ \t]*\r?\n',
    re.S,
)
# <orderEntry type="library" name="JUnit..." level="application|project" />
LIB_REF_RE = re.compile(
    r'[ \t]*<orderEntry type="library"[^>]*name="JUnit[^"]*"[^>]*/>[ \t]*\r?\n'
)
REFERENCES_JUNIT_RE = re.compile(r'name="JUnit[^"]*"')


def rewrite_iml(text, lib_name):
    nl = "\r\n" if "\r\n" in text else "\n"
    new_entry = f'    <orderEntry type="library" name="{lib_name}" level="project" />{nl}'
    stripped = MODULE_LIB_RE.sub("", text)
    stripped = LIB_REF_RE.sub("", stripped)
    idx = stripped.rfind("  </component>")
    if idx == -1:
        raise ValueError("no </component> found")
    return stripped[:idx] + new_entry + stripped[idx:]


def library_xml(lib_name, jars, rel_lib, nl):
    roots = "".join(
        f'      <root url="jar://$PROJECT_DIR$/{rel_lib}/{j}!/" />{nl}' for j in jars
    )
    return (
        f'<component name="libraryTable">{nl}'
        f'  <library name="{lib_name}">{nl}'
        f"    <CLASSES>{nl}{roots}    </CLASSES>{nl}"
        f"    <JAVADOC />{nl}"
        f"    <SOURCES />{nl}"
        f"  </library>{nl}"
        f"</component>{nl}"
    )


def find_imls(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for f in filenames:
            if f.endswith(".iml"):
                yield os.path.join(dirpath, f)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", help="repo root: searched for .iml files; shared jars go in <root>/lib")
    ap.add_argument("--junit", choices=PROFILES, default="4", help="JUnit major version (default 4)")
    ap.add_argument("--all", action="store_true", help="also add JUnit to .iml files that do not reference it")
    ap.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    args = ap.parse_args()

    prof = PROFILES[args.junit]
    lib_name = prof["lib_name"]
    cache = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".jar-cache")

    jar_paths = [fetch_jar(g, a, v, cache) for g, a, v in prof["jars"]]
    jar_names = [os.path.basename(p) for p in jar_paths]
    root = os.path.abspath(args.root)
    shared_lib = os.path.join(root, "lib")
    if not args.dry_run:
        os.makedirs(shared_lib, exist_ok=True)
        for p in jar_paths:
            shutil.copy2(p, os.path.join(shared_lib, os.path.basename(p)))

    changed = skipped = 0
    for iml in sorted(find_imls(args.root)):
        with open(iml, newline="", encoding="utf-8") as fh:
            text = fh.read()
        if not args.all and not REFERENCES_JUNIT_RE.search(text):
            skipped += 1
            continue
        proj = os.path.dirname(iml)
        nl = "\r\n" if "\r\n" in text else "\n"
        print(("[dry-run] " if args.dry_run else "") + f"fixing {os.path.relpath(iml, args.root)}")
        if args.dry_run:
            changed += 1
            continue

        # Remove stale per-project jar copies (only the jars this script manages).
        old_lib = os.path.join(proj, "lib")
        for j in jar_names:
            old = os.path.join(old_lib, j)
            if os.path.isfile(old):
                os.remove(old)
        if os.path.isdir(old_lib) and not os.listdir(old_lib):
            os.rmdir(old_lib)

        rel_lib = os.path.relpath(shared_lib, proj).replace(os.sep, "/")

        libxml_dir = os.path.join(proj, ".idea", "libraries")
        os.makedirs(libxml_dir, exist_ok=True)
        with open(os.path.join(libxml_dir, f"{lib_name}.xml"), "w", newline="", encoding="utf-8") as fh:
            fh.write(library_xml(lib_name, jar_names, rel_lib, nl))

        # Idempotent: strip any previous entry, then add the project-level one.
        with open(iml, "w", newline="", encoding="utf-8") as fh:
            fh.write(rewrite_iml(text, lib_name))
        changed += 1

    print(f"\n{'Would fix' if args.dry_run else 'Fixed'} {changed} module(s); skipped {skipped} with no JUnit reference.")


if __name__ == "__main__":
    sys.exit(main())
