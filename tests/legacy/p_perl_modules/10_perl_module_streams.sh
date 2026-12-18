#!/bin/bash
# The perl module family is built once per supported perl stream, one context
# each, and all contexts of a build batch share one modulemd version. dnf only
# considers the newest version of a module stream, so when a batch is split
# across versions, or misses the context of a supported perl stream, enabling
# the module next to that perl stream fails outright (exit 1).
#
# The newest version of every perl module stream is therefore checked in the
# metadata first: it must carry a context for every supported perl stream.
# Then every module is enabled next to every supported perl stream.
#
# 'dnf module enable perl-DBI:1.641' also enables the perl stream its context
# requires, so every stream is reset before the next one is checked and the
# system is left as it was found.
#
# dnf is slow to start and re-reads the repository metadata every time, so the
# modules are enabled in a single call per stream. That is the green path; only
# when it fails are they retried one by one, to name the module at fault.

t_SkipReleaseLessThan 8 'no modularity'

t_Log "Running $0 - checking perl module streams against the supported perl streams"

perl_modules="perl-DBI:1.641 perl-YAML:1.24 perl-FCGI:0.78 perl-IO-Socket-SSL:2.066
              perl-App-cpanminus:1.7044 perl-DBD-MySQL:4.046 perl-DBD-Pg:3.7
              perl-DBD-SQLite:1.58 perl-libwww-perl:6.34"

# every stream the checks below can enable, directly or as a dependency
perl_streams="perl perl-DBI perl-YAML perl-FCGI perl-IO-Socket-SSL
              perl-App-cpanminus perl-DBD-MySQL perl-DBD-Pg perl-DBD-SQLite
              perl-libwww-perl"

# The perl streams the perl module family is still built for. New batches of
# the perl-* modules in RHEL 8 come with contexts for these streams only; the
# retired streams (5.24 and 5.30) keep just the contexts of old batches, so
# 'dnf module enable perl:5.24 perl-libwww-perl:6.34' fails on RHEL as well.
# Neither the perl modulemd nor the module defaults mark a stream as retired,
# and the contexts of old batches still name every stream, so the list cannot
# be read from the metadata and is kept here. The other perl streams in the
# repository are only reported.
supported_streams=${PERL_SUPPORTED_STREAMS:-"5.26 5.32"}

# one module listing for everything below, instead of a dnf call per module
module_list=$(dnf -q module list 2>/dev/null)
streams=$(printf '%s\n' "${module_list}" | awk '$1 == "perl" {print $2}' | sort -uV)

available=
for module in $perl_modules; do
    if printf '%s\n' "${module_list}" | awk '{print $1}' | grep -qx "${module%%:*}"; then
        available="${available} ${module}"
    fi
done

if [ -z "${available}" ]; then
    t_Log "  no perl modules in this release, nothing to check"
    t_CheckExitStatus 0
    exit 0
fi

ret_val=0

checked=
for stream in $supported_streams; do
    if printf '%s\n' "${streams}" | grep -qxF "${stream}"; then
        checked="${checked} ${stream}"
    else
        t_Log "  perl:${stream}: supported, but not in the repository"
        ret_val=1
    fi
done
unsupported=$(printf '%s\n' ${streams} | grep -vxF -f <(printf '%s\n' ${supported_streams}) | xargs)
t_Log "  perl streams supported:${checked:- none}; not supported, not checked: ${unsupported:-none}"

# One line per module context: "name:stream version context perl-streams",
# perl-streams being the comma-separated streams of its perl requirement, '*'
# for any stream and '-' for none. A context listed by several repositories
# collapses into one line.
contexts=$(dnf -q module info $available 2>/dev/null | awk '
    function flush() { if (n != "") print n ":" s, v, c, p; n = "" }
    /^Name /                  { flush(); n = $3; s = v = c = ""; p = "-"; req = 0 }
    /^Stream /                { s = $3 }
    /^Version /               { v = $3 }
    /^Context /               { c = $3 }
    /^Requires /              { req = 1 }
    /^[A-Z]/ && !/^Requires / { req = 0 }
    req && /[: ]perl:\[/ {
        match($0, /perl:\[[^]]*\]/)
        p = substr($0, RSTART + 6, RLENGTH - 7)
        gsub(/ /, "", p)
        if (p == "") p = "*"
    }
    END { flush() }' | sort -u)

for module in $available; do
    mine=$(printf '%s\n' "${contexts}" | awk -v m="${module}" '$1 == m')
    if [ -z "${mine}" ]; then
        t_Log "  ${module}: no contexts in 'dnf module info'"
        ret_val=1
        continue
    fi
    if ! printf '%s\n' "${mine}" | awk '$4 != "-" {f = 1} END {exit !f}'; then
        t_Log "  ${module}: no context requires perl, nothing to check"
        continue
    fi

    newest=$(printf '%s\n' "${mine}" | awk '{print $2}' | sort -n | tail -1)
    found=
    missing=
    for stream in $checked; do
        # contexts built for this perl stream, as "version context", newest first
        built=$(printf '%s\n' "${mine}" | awk -v s="${stream}" '
            {n = split($4, a, ","); for (i = 1; i <= n; i++) if (a[i] == s || a[i] == "*") print $2, $3}' |
            sort -rn)
        context=$(printf '%s\n' "${built}" | awk -v v="${newest}" '$1 == v {print $2; exit}')
        if [ -n "${context}" ]; then
            found="${found} perl:${stream}=${context}"
        elif [ -n "${built}" ]; then
            missing="${missing}; no perl:${stream} context in this version (split batch? newest one is in ${built%% *})"
        else
            missing="${missing}; no context for perl:${stream}"
        fi
    done
    others=$(printf '%s\n' "${mine}" | awk -v v="${newest}" -v s=" ${checked} " '
        $2 == v {n = split($4, a, ","); for (i = 1; i <= n; i++) if (index(s, " " a[i] " ") == 0) print a[i]}' |
        sort -uV | xargs)
    others=${others:+ (also built for unsupported perl ${others})}

    if [ -n "${missing}" ]; then
        t_Log "  ${module} version ${newest}:${found}${missing}: FAILED${others}"
        ret_val=1
    else
        t_Log "  ${module} version ${newest}:${found}: OK${others}"
    fi
done

for stream in $checked; do
    dnf -y module reset $perl_streams &>/dev/null
    if ! dnf -y module enable "perl:${stream}" &>/tmp/enable_perl_${stream}.log; then
        t_Log "  perl:${stream}: FAILED to enable"
        ret_val=1
        continue
    fi

    if dnf -y module enable $available &>/tmp/enable_all_${stream}.log; then
        t_Log "  perl:${stream}: all perl modules enable OK"
        continue
    fi

    # retry one at a time so the log names the module at fault
    for module in $available; do
        name=${module%%:*}
        dnf -y module reset $perl_streams &>/dev/null
        dnf -y module enable "perl:${stream}" &>/dev/null
        if dnf -y module enable "$module" &>/tmp/enable_${name}.log; then
            t_Log "  perl:${stream} + ${module}: OK"
        else
            t_Log "  perl:${stream} + ${module}: FAILED to enable"
            grep -E 'requires module|conflicting requests' /tmp/enable_${name}.log | head -3
            ret_val=1
        fi
    done
done

# Leave the system as we found it
dnf -y module reset $perl_streams &>/dev/null

t_CheckExitStatus $ret_val
