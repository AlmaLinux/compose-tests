#!/bin/bash
. /usr/share/beakerlib/beakerlib.sh || exit 1

# dnf's python: platform-python on 8, python3 later
PYTHON=python3
[ -x /usr/libexec/platform-python ] && PYTHON=/usr/libexec/platform-python

rlJournalStart

  rlPhaseStartSetup
  rlRun "dnf -q repolist --enabled" 0 "Repositories to check"
  rlPhaseEnd

  rlPhaseStartTest "Modular RPMs match the modulemd documents of their repository"
  rlRun "$PYTHON ./orphans.py --exceptions ./exceptions.txt" 0
  rlPhaseEnd

rlJournalEnd
