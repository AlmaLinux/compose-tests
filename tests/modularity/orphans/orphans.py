#!/usr/bin/python3
"""Modular RPMs against the modulemd documents of their own repository.

Every enabled repository is checked on its own, with the metadata dnf
downloads for it:

  orphan   an RPM built in a module (".module_el" in its release) that no
           modulemd document of the repository lists in artifacts.rpms.
           dnf takes it for a non-modular RPM, picks it when its EVR is the
           highest, then fails the transaction: "No available modular
           metadata for modular package".
  missing  an artifact of a modulemd document of the repository that the
           repository does not carry (sources, debuginfo and debugsource
           aside: they live in other repositories).
  hash     an artifact whose release names the context of another module.
           The "+<build>+<hash>" suffix of a module build's release is
           sha1("<name>.<stream>.<version>.<context>")[:8]. An artifact of
           module M whose hash is the hash of a modulemd document of module N
           in the repository, and of none of M, was built in N.
           A hash that names no modulemd document of the repository is only
           counted: modules reuse components of older versions, and the
           repositories keep only the newest versions of a stream.

An orphan is reported with the module context its hash names, when a modulemd
document of any enabled repository or an advisory of updateinfo names it.

Which repositories: when the CI added its own repositories (ids ending in
"-pulp" or "-pungi"), only those, as they hold the state the run gates; the
system repositories of the guest are the published state, and a problem there
must not stop the sync that fixes it. Otherwise every enabled repository.
--repos REGEX picks the repository ids to check instead.

Exceptions: --exceptions FILE, lines "<major> <check> <pattern>  # why", the
pattern an fnmatch glob over "<name>-<epoch>:<version>-<release>.<arch>".
A problem that an exception covers is printed but does not fail the check.

Exit codes: 0 no problem, 1 problems, 2 the check could not run.
Runs with the python of dnf: python3, platform-python on 8.
"""

import argparse
import bz2
import fnmatch
import gzip
import hashlib
import io
import lzma
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict

import dnf
import hawkey

# ".module_el9.8.0+231+ead52bf3", also "+module+el8.4.0+..." of RHEL builds,
# with whatever a rebuild appends after it (".alma.1", ".3").
MODULE_RELEASE = re.compile(r'[.+]module[_+]el[0-9._]*\+(?P<build>[0-9]+)\+(?P<hash>[0-9a-f]{8})')
NEVRA = re.compile(r'^(?P<name>.+)-(?P<epoch>[0-9]+):(?P<version>[^-]+)-(?P<release>[^-]+)\.(?P<arch>[^.]+)$')
DEBUG_NAME = re.compile(r'-debug(info|source)$')
CHECKS = ('orphan', 'missing', 'hash')
# repositories the compose-tests workflows add to the guests
CI_REPO = re.compile(r'-(pulp|pungi)$')


def nsvc_hash(name, stream, version, context):
    return hashlib.sha1('.'.join((name, stream, str(version), context)).encode()).hexdigest()[:8]


def build_tag(release):
    m = MODULE_RELEASE.search(release)
    return (m.group('build'), m.group('hash')) if m else None


def nevra_of(pkg):
    return '{}-{}:{}-{}.{}'.format(pkg.name, pkg.epoch, pkg.version, pkg.release, pkg.arch)


def open_metadata(path):
    if path.endswith('.gz'):
        return gzip.open(path)
    if path.endswith('.xz'):
        return lzma.open(path)
    if path.endswith('.bz2'):
        return bz2.open(path)
    if path.endswith('.zst'):
        out = subprocess.run(['zstd', '-dc', path], stdout=subprocess.PIPE, check=True).stdout
        return io.BytesIO(out)
    return open(path, 'rb')


def advisory_contexts(repo):
    """{hash: {(nsvc, advisory id)}} of the module contexts that updateinfo names."""
    found = defaultdict(set)
    try:
        path = repo._repo.getMetadataPath('updateinfo')
    except Exception:
        return found
    if not path:
        return found
    try:
        advisory = None
        for event, el in ET.iterparse(open_metadata(path), events=('start', 'end')):
            if event == 'start' and el.tag == 'update':
                advisory = None
            elif event == 'end' and el.tag == 'id':
                advisory = el.text
            elif event == 'end' and el.tag == 'module':
                n, s, v, c = (el.get(k) for k in ('name', 'stream', 'version', 'context'))
                if n and s and v and c:
                    found[nsvc_hash(n, s, v, c)].add(('{}:{}:{}:{}'.format(n, s, v, c), advisory))
            elif event == 'end' and el.tag == 'update':
                el.clear()
    except (OSError, ET.ParseError, subprocess.CalledProcessError, FileNotFoundError) as e:
        print('  note: {}: cannot read updateinfo for hints: {}'.format(repo.id, e))
    return found


def read_exceptions(path, major):
    rules = []
    if not path:
        return rules
    with open(path) as f:
        for lineno, line in enumerate(f, 1):
            line = line.split('#', 1)[0].strip()
            if not line:
                continue
            fields = line.split()
            if len(fields) != 3 or fields[1] not in CHECKS:
                raise ValueError('{}:{}: expected "<major> <{}> <pattern>"'.format(path, lineno, '|'.join(CHECKS)))
            if fields[0] == major:
                rules.append({'check': fields[1], 'pattern': fields[2], 'line': lineno, 'used': 0})
    return rules


def excepted(rules, check, nevra):
    for rule in rules:
        if rule['check'] == check and fnmatch.fnmatchcase(nevra, rule['pattern']):
            rule['used'] += 1
            return True
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--exceptions', help='file of known problems, see the module docstring')
    ap.add_argument('--major', help='release major version for the exceptions, default: from $releasever')
    ap.add_argument('--repos', help='regex of the repository ids to check, default: see the module docstring')
    args = ap.parse_args(argv)

    base = dnf.Base()
    base.conf.read()
    base.read_all_repos()
    base.fill_sack(load_system_repo=False)
    major = args.major or re.match(r'[0-9]*', base.conf.substitutions.get('releasever', '')).group(0)
    rules = read_exceptions(args.exceptions, major)

    packages = defaultdict(dict)
    for pkg in base.sack.query(flags=hawkey.IGNORE_EXCLUDES).available():
        packages[pkg.reponame][nevra_of(pkg)] = pkg
    try:
        modulemds = list(base._moduleContainer.getModulePackages())
    except AttributeError:
        modulemds = []
    modules = defaultdict(list)
    for md in modulemds:
        modules[md.getRepoID()].append(md)

    repos = sorted(base.repos.iter_enabled(), key=lambda r: r.id)
    if args.repos:
        wanted = re.compile(args.repos)
    elif any(CI_REPO.search(r.id) for r in repos):
        wanted = CI_REPO
    else:
        wanted = re.compile('')
    checked = [r for r in repos if wanted.search(r.id)]
    skipped = [r.id for r in repos if r not in checked]
    if skipped:
        print('not checked: {} (only the repositories matching {!r})'.format(', '.join(skipped), wanted.pattern))
    if not checked:
        raise ValueError('no enabled repository matches {!r}'.format(wanted.pattern))
    # {hash: {nsvc: {where it is named}}}, to name the module of an orphan
    hints = defaultdict(lambda: defaultdict(set))
    for repo in repos:
        for h, named in advisory_contexts(repo).items():
            for nsvc, adv in named:
                hints[h][nsvc].add(adv)
    for md in modulemds:
        h = nsvc_hash(md.getName(), md.getStream(), md.getVersion(), md.getContext())
        nsvc = '{}:{}:{}:{}'.format(md.getName(), md.getStream(), md.getVersion(), md.getContext())
        hints[h][nsvc].add('modulemd in {}'.format(md.getRepoID()))

    failed = 0
    for repo in checked:
        pkgs, mds = packages.get(repo.id, {}), modules.get(repo.id, [])
        # sources and debuginfo live in repositories without modules.yaml
        modular = {n: p for n, p in pkgs.items() if build_tag(p.release)
                   and p.arch != 'src' and not DEBUG_NAME.search(p.name)}
        try:
            revision = repo._repo.getRevision()
        except Exception:
            revision = '?'
        print('== {} (revision {}, {})'.format(repo.id, revision, ', '.join(repo.baseurl or [repo.metalink or repo.mirrorlist or '?'])))
        print('   {} packages, {} of them modular, {} modulemd documents'.format(len(pkgs), len(modular), len(mds)))
        if not modular and not mds:
            continue
        if getattr(repo, 'module_hotfixes', False):
            print('   module_hotfixes=1: modular RPMs outside modulemd are intended, skipped')
            continue

        artifacts = defaultdict(set)
        contexts = defaultdict(set)
        owner = {}
        for md in mds:
            h = nsvc_hash(md.getName(), md.getStream(), md.getVersion(), md.getContext())
            contexts[md.getName()].add(h)
            owner[h] = '{}:{}:{}:{}'.format(md.getName(), md.getStream(), md.getVersion(), md.getContext())
            for a in md.getArtifacts():
                artifacts[a].add(md.getName())
        unknown = defaultdict(set)

        problems = {c: [] for c in CHECKS}
        for n, p in modular.items():
            if n not in artifacts:
                problems['orphan'].append(n)
        for a, names in artifacts.items():
            m = NEVRA.match(a)
            if not m or m.group('arch') == 'src' or DEBUG_NAME.search(m.group('name')):
                continue
            if a not in pkgs:
                problems['missing'].append(a)
            tag = build_tag(m.group('release'))
            if not tag or any(tag[1] in contexts[name] for name in names):
                continue
            if tag[1] in owner:
                problems['hash'].append(a)
            else:
                unknown[tuple(sorted(names))].add(tag)

        for check in CHECKS:
            found = sorted(problems[check])
            if not found:
                continue
            new = [n for n in found if not excepted(rules, check, n)]
            failed += len(new)
            print('   {} {}: {} ({} known in the exceptions)'.format(
                'FAIL' if new else 'known', check, len(found), len(found) - len(new)))
            by_tag = defaultdict(list)
            for n in found:
                by_tag[build_tag(NEVRA.match(n).group('release')) or ('-', '-')].append(n)
            for (build, h), names in sorted(by_tag.items()):
                if check == 'orphan':
                    named = ['{} ({})'.format(nsvc, ', '.join(sorted(where)))
                             for nsvc, where in sorted(hints.get(h, {}).items())]
                    print('     +{}+{}: built in {}'.format(
                        build, h, '; '.join(named) or 'a context no modulemd or advisory of an enabled repository names'))
                elif check == 'hash':
                    print('     +{}+{}: built in {}, listed by module {}'.format(
                        build, h, owner[h], ', '.join(sorted(artifacts[names[0]]))))
                for n in names:
                    print('       {}{}'.format(n, '' if n in new else '  (exception)'))
        if unknown:
            print('   note: artifacts of reused builds, their context is not in this repository: {}'.format(
                ', '.join('{} ({} builds)'.format('/'.join(k), len(v)) for k, v in sorted(unknown.items()))))
        if not any(problems.values()):
            print('   OK: every modular RPM is an artifact, every artifact is here, no artifact of another module')

    for rule in rules:
        if not rule['used']:
            print('note: exception line {} ({} {}) matched nothing, remove it once the repositories are fixed'.format(
                rule['line'], rule['check'], rule['pattern']))
    print('{} problem(s) outside the exceptions'.format(failed))
    return 1 if failed else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, dnf.exceptions.Error) as e:
        print('orphans: {}'.format(e), file=sys.stderr)
        sys.exit(2)
