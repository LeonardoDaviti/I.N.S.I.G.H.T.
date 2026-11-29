#!/bin/sh
# The browser service's start (0293). Stale locks first: a killed container leaves Chromium's profile lock behind
# (the next Chromium refuses the profile), and a stopped container keeps the display's lock in its own filesystem
# (the next Xvfb refuses :99). Both broke a restart in the lab; the API clears them again before each session.
for profile in /profiles/*/; do
  rm -f "$profile/SingletonLock" "$profile/SingletonSocket" "$profile/SingletonCookie"
done
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99
exec python3 -m service.app
