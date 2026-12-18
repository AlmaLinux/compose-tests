#!/bin/bash
# This test will verify that kmod-kvdo is correctly signed with correct cert in the CA chain

t_Log "Running $0 -  Verifying that kmod-kvdo is correctly signed with correct cert"

arch=$(uname -m)

if [[ $os_name == "centos" ]]; then
  t_Log "CentOS detected, exiting"
  exit 0
fi

if [ "$centos_ver" -ne "8" -a "$centos_ver" -ne "9" ]; then
  t_Log "non 8 or 9 => SKIPPING"
  exit 0
fi

if [[ "$arch" = "x86_64" ]] ; then
    t_InstallPackage kmod-kvdo
    MODULES=$(rpm -ql kmod-kvdo | grep '\.ko\(\.xz\)\?$')
    if [ -z "$MODULES" ]; then
        t_Log "kmod-kvdo ships no kernel modules"
        t_CheckExitStatus 1
    fi
    for i in $MODULES; do
        t_Log "Checking the signature of $i"
        modinfo $i | grep -E '^(signer|sig_key|sig_hashalgo):'
        [ "$(modinfo -F sig_key $i)" = "$kmod_sb_key" ]
        t_CheckExitStatus $?
    done
else
  t_Log "not x86_64 arch - aren't using kmod-kvdo"
  exit 0
fi

