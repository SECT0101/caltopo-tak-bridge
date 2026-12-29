# Changelog

CalTopo TAK Bridge versions. Newest first.

## 1.0.3
The bridge works as before. Only the infra-TAK version changes: run its new installer once, because the Update button doesn't bring this fix.

- Security, infra-TAK: if infra-TAK couldn't limit the CalTopo Bridge to Authentik admins while it was being deployed, Deploy still finished, and any Authentik user could have opened the page until the console next started. Deploy now stops instead

## 1.0.2
The bridge works as before. Only the infra-TAK version changes: run its new installer once.

- infra-TAK: an infra-TAK update no longer takes the CalTopo Bridge out of the Marketplace. A small script puts it back before infra-TAK's console starts. If the new infra-TAK is too different, infra-TAK runs without it instead of failing
- infra-TAK: the installer works on any infra-TAK version it fits, not only 10.5.1-alpha. It checks first, and changes nothing if it doesn't fit

## 1.0.1
- Security: anyone who could reach the setup page could send it broken requests, without signing in, and each one wrote an error to the page's log. Enough of them pushed the record of sign-ins and wrong passwords out of it. Broken requests now get a plain answer and leave nothing in the log

## 1.0.0
First release.

- Follows one or more CalTopo (or SARTopo) maps and keeps TAK showing what is on them: markers, lines, areas, assignments, clues and live tracks, in ATAK, WinTAK and CloudTAK
- Markers show with CalTopo's own pictures, from the CalTopo icon set that comes with the bridge. The Icons screen downloads it, pushes it to TAK Server, or sends it straight to a TAK user
- Sends TAK users' positions to CalTopo as live tracks, with no CalTopo account needed
- Sends markers, lines and areas drawn in TAK to a CalTopo map, and their edits and deletes
- A direction (both ways, CalTopo to TAK only, or TAK to CalTopo only) and filters for each map
- A setup page for every setting, with Status and Log screens and Start, Stop and Restart buttons
- Three versions: a Windows or Linux computer, Docker for any TAK Server, and an infra-TAK Marketplace module that signs in through Authentik and updates from this repository's releases
- Never retries fast: when CalTopo or TAK Server can't be reached, it waits longer between each try
