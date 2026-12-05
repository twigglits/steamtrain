#!/bin/sh
# Verify an installed steamtrain-data package inside a throwaway container.
#
#   verify-data-package.sh "<install command>" "<remove command>"
#
# Runs as root. The data package is one JSON file and its licence notice; what
# it can get wrong is where the file lands, shipping something executable, the
# ODbL notice going missing, or removal leaving a directory behind.
set -eu

install_cmd=$1
remove_cmd=$2
data=/usr/share/steamtrain/suggestions.json
notice=/usr/share/doc/steamtrain-data/copyright

# Everything executable before the install, to compare against afterwards.
executables() {
    find /usr/bin /usr/sbin /usr/lib /usr/libexec -type f -perm -u+x 2>/dev/null | sort
}
executables > /tmp/before

echo "--- install"
sh -c "$install_cmd"

echo "--- layout"
test -f "$data" || { echo "FAIL: $data missing"; exit 1; }
test -f "$notice" || { echo "FAIL: $notice missing"; exit 1; }
test -s "$data" || { echo "FAIL: $data is empty"; exit 1; }
[ "$(head -c 1 "$data")" = "{" ] || { echo "FAIL: $data is not a JSON object"; exit 1; }
for file in "$data" "$notice"; do
    mode=$(stat -c %a "$file")
    [ "$mode" = 644 ] || { echo "FAIL: $file has mode $mode, not 644"; exit 1; }
done

echo "--- the ODbL notice ships with the data"
test -f "$notice" || { echo "FAIL: $notice missing"; exit 1; }
grep -q "Open Database License" "$notice" || { echo "FAIL: $notice does not name the ODbL"; exit 1; }
grep -q "ProtonDB" "$notice" || { echo "FAIL: $notice does not credit ProtonDB"; exit 1; }

echo "--- data only: nothing executable"
# grep, not cmp or diff: a minimal Fedora image may not have diffutils
executables > /tmp/after
if grep -vxFf /tmp/before /tmp/after > /tmp/added; then
    echo "FAIL: the data package installed an executable:"; cat /tmp/added; exit 1
fi

echo "--- installing writes nothing a user owns"
useradd -m tester
if find /home/tester -name '*steamtrain*' -print -quit | grep -q .; then
    echo "FAIL: install wrote into a fresh HOME"; exit 1
fi

echo "--- removal leaves no orphans"
sh -c "$remove_cmd"
test ! -e "$data" || { echo "FAIL: $data survived removal"; exit 1; }
test ! -d /usr/share/steamtrain || { echo "FAIL: /usr/share/steamtrain survived removal"; ls -la /usr/share/steamtrain; exit 1; }

echo "OK"
