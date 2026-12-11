#!/bin/sh
# Verify an installed steamtrain package inside a throwaway container.
#
# Runs as root in the container. Takes the family-specific install and remove
# commands as arguments so the same checks run identically on every family:
#
#   verify-package.sh "<install command>" "<remove command>"
#
# Checks the properties a package can silently get wrong, in particular that
# installing changes nothing a user owns: a system package must not schedule
# writes to every account's Steam configuration.
set -eu

install_cmd=$1
remove_cmd=$2

echo "--- install"
sh -c "$install_cmd"

echo "--- FR-5: layout"
# One package holds both programs: the command and its settings window.
test -x /usr/bin/steamtrain || { echo "FAIL: /usr/bin/steamtrain missing"; exit 1; }
test -x /usr/bin/steamtrain-gui || { echo "FAIL: /usr/bin/steamtrain-gui missing"; exit 1; }
# Nothing under /usr/share/doc is checked here: a minimized Ubuntu image has
# dpkg leave that directory out, so the licence texts are checked in the
# package itself, where it is built.
for path in /usr/lib/steamtrain/steamtrain_gui/__main__.py \
            /usr/share/applications/steamtrain.desktop; do
    test -f "$path" || { echo "FAIL: $path missing"; exit 1; }
done

echo "--- nothing can run without the settings window"
# Scheduled runs live in the GUI process and end with it. A unit file shipped
# here would be a second, invisible way for steamtrain to write to Steam.
test ! -e /usr/lib/systemd/user/steamtrain.timer \
  || { echo "FAIL: package ships a systemd timer"; exit 1; }
test ! -e /usr/lib/systemd/user/steamtrain.service \
  || { echo "FAIL: package ships a systemd service"; exit 1; }

echo "--- FR-6 / AD-9: installing mutates nothing a user owns"
useradd -m tester
if find /home/tester -name '*steamtrain*' -print -quit | grep -q .; then
    echo "FAIL: install wrote into a fresh HOME"; exit 1
fi

echo "--- the shipped binary needs no interpreter"
# The package depends on PyQt6 for the window, but the command must go on
# needing nothing: that is what lets the same binary ship alone in the release
# tarball. A wrapper script would pass every other check here and then fail on
# a machine without whatever it invokes.
head -c 4 /usr/bin/steamtrain | grep -q "ELF" \
  || { echo "FAIL: /usr/bin/steamtrain is not an ELF binary"; head -c 64 /usr/bin/steamtrain; exit 1; }

echo "--- runs as an unprivileged user"
# chroot --userspec rather than su, runuser or setpriv. A minimal Fedora image
# has none of those three: util-linux-core ships neither setpriv nor su.
# chroot is coreutils, which every image has, and naming the user rather than
# an id avoids the uid differing between distributions.
as_tester() {
    chroot --userspec=tester:tester / \
        env HOME=/home/tester PATH=/usr/bin:/bin "$@"
}

as_tester steamtrain --version

# The exit status is deliberately not asserted here. There is no Steam
# installation in a throwaway container, so this run reports the no-steam-root
# guardrail and exits 1 - which is the correct answer, and exactly the shape a
# client has to cope with. What must hold is that the stream is well formed and
# terminated, whatever the outcome.
as_tester steamtrain status --json > /tmp/status.ndjson || true
test -s /tmp/status.ndjson || { echo "FAIL: --json produced no records"; exit 1; }
last=$(grep -v '^[[:space:]]*$' /tmp/status.ndjson | tail -n 1)
case "$last" in
    *'"kind":"result"'*|*'"kind": "result"'*) ;;
    *) echo "FAIL: stream did not end with a result record: $last"; exit 1 ;;
esac
case "$last" in
    *'"v":1'*|*'"v": 1'*) ;;
    *) echo "FAIL: result record carries no wire version: $last"; exit 1 ;;
esac
echo "  --json stream ends with a versioned result record"

echo "--- the window is built against this distribution's Python and Qt"
# Built, not shown: the launcher would open a window and wait for it to close.
# This is the same module the launcher runs, on the path it puts it on, and it
# must be the same version as the command it drives - a mismatch is the one
# thing the window refuses to start over.
gui_version=$(as_tester env QT_QPA_PLATFORM=offscreen PYTHONPATH=/usr/lib/steamtrain \
    python3 -c '
from PyQt6.QtWidgets import QApplication
from steamtrain_gui import __version__, window
app = QApplication([])
win = window.MainWindow(__version__, __version__)
win.schedule.stop()
print(__version__)') || { echo "FAIL: the settings window could not be built"; exit 1; }
core_version=$(as_tester steamtrain --version | awk '{print $NF}')
test "$gui_version" = "$core_version" \
  || { echo "FAIL: window is $gui_version but the command is $core_version"; exit 1; }
grep -q 'python3 -m steamtrain_gui' /usr/bin/steamtrain-gui \
  || { echo "FAIL: /usr/bin/steamtrain-gui does not launch the window"; exit 1; }
echo "  window and command are both $core_version"

echo "--- installing still wrote nothing into the user's HOME"
# The commands above are the first thing to run as this user, and reading
# status must not create a config file either.
if find /home/tester -name '*steamtrain*' -print -quit | grep -q .; then
    echo "FAIL: a read-only command wrote into HOME"; find /home/tester -name '*steamtrain*'; exit 1
fi

echo "--- NFR-8: removal leaves no orphans"
sh -c "$remove_cmd"
test ! -e /usr/bin/steamtrain || { echo "FAIL: binary survived removal"; exit 1; }
test ! -e /usr/bin/steamtrain-gui || { echo "FAIL: launcher survived removal"; exit 1; }
test ! -e /usr/share/applications/steamtrain.desktop \
  || { echo "FAIL: desktop entry survived removal"; exit 1; }
test ! -d /usr/lib/steamtrain || { echo "FAIL: lib dir survived removal"; ls -R /usr/lib/steamtrain; exit 1; }

echo "OK"
