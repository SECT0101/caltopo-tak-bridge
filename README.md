# CalTopo TAK Bridge – CalTopo maps in TAK, and TAK in CalTopo

<p align="center"><img src="docs/logo.png" width="260" alt="CalTopo TAK Bridge: an orange-edged embroidered patch with a mountain ridgeline top, shaded topo map, compass, search dog on a scent trail and a TAK phone"></p>

[![Buy Me a Coffee](https://img.shields.io/badge/Buy_me_a_coffee-support-FFDD00?logo=buymeacoffee&logoColor=black)](https://www.buymeacoffee.com/sect0101)

**Keeps TAK showing what is on your CalTopo (or SARTopo) maps, and puts TAK users and what they draw on those maps.** Markers, lines, areas, assignments, clues and live tracks appear in ATAK, WinTAK and CloudTAK with CalTopo's own pictures, and change or disappear when they change or are deleted in CalTopo. It runs on a Windows or Linux computer, in Docker beside any TAK Server, or as an [infra-TAK](https://github.com/takwerx/infra-TAK) Marketplace app that signs people in through Authentik. It replaces the Node-RED caltopo-streamer flow.

> Current version: 1.0.2

<p align="center"><img src="docs/screenshots/status.png" width="900" alt="The setup page's Status screen"></p>

## Features

- **CalTopo to TAK:** one or more maps at once, picked from a list of your CalTopo maps or added by their ID. Each item keeps its place in TAK while it is on the map, and edits and deletes in CalTopo follow
- **CalTopo's own pictures:** markers show in TAK with the same picture they have in CalTopo, from the CalTopo icon set that comes with the bridge. The Icons screen downloads it, pushes it to TAK Server, or sends it straight to a TAK user
- **Assignments** with their number, team, status and details, colored by status
- **Clues, and live tracks** (the CalTopo app, inReach, APRS and other trackers) with a short trail
- **Filters for each map:** what comes into TAK, which folders, and how old, so a busy search doesn't fill TAK screens with lines
- **TAK users to CalTopo:** their positions show as live tracks on your maps, with no CalTopo account needed
- **TAK drawings to CalTopo:** markers, lines and areas drawn in TAK go to a CalTopo map, and their edits and deletes follow
- **A direction for each map:** both ways, CalTopo to TAK only, or TAK to CalTopo only
- **A setup page** for every setting, with Status and Log screens and Start, Stop and Restart buttons
- **Careful with outside servers:** when CalTopo or TAK Server can't be reached, it waits longer between each try and never retries fast
- **Three versions:** a Windows or Linux computer, Docker for any TAK Server, and an infra-TAK Marketplace app

## Screenshots

| | |
|---|---|
| <img src="docs/screenshots/maps.png" width="440" alt="Maps"> | <img src="docs/screenshots/to-caltopo.png" width="440" alt="To CalTopo"> |
| Maps, with one map's settings open | To CalTopo (TAK users' positions) |
| <img src="docs/screenshots/tak.png" width="440" alt="TAK"> | <img src="docs/screenshots/icons.png" width="440" alt="Icons"> |
| TAK (server and certificates) | Icons (the CalTopo icon set) |

All screenshots use demo data.

## Requirements

| | |
|---|---|
| CalTopo | A map that anyone with the link can view. No CalTopo account is needed for that. To send markers and drawings from TAK to CalTopo, and to get a list of your maps: your own CalTopo account (free or paid) with edit rights on the map, or a CalTopo Team service account |
| TAK Server | A client certificate for the bridge (a `.p12`, or a `.pem` and `.key`) and the server's certificate authority (the truststore `.p12`, or a `.pem`). The TAK group the bridge's items reach is set by that certificate on the TAK Server. For live tracks in a group of their own, get a second certificate |
| Windows computer | Python 3.11 or newer, installed for all users (see below) |
| Linux computer | systemd, and Ubuntu, Debian or Raspberry Pi OS 64-bit (tried on Ubuntu 22.04 and 24.04 and Debian 12), or Fedora, Rocky, Alma or RHEL (not tried yet). Python 3.11 or newer is installed for you where the system offers it |
| Docker | A Linux server (amd64 or arm64) with Docker Engine and its Compose plugin (`docker compose version` shows it) |
| infra-TAK | infra-TAK (tried on 10.5.1-alpha and 10.5.2-alpha) with Authentik, and a DNS name `caltopo.<your domain>` pointing at the server |

## Quick start

The bridge comes in three versions, for three kinds of place to run it. Each is the same bridge with the same setup page. They differ in how they are installed, updated and signed in to. Download them from the [latest release](https://github.com/SECT0101/caltopo-tak-bridge/releases/latest).

| Version | Download | Setup page sign-in |
| --- | --- | --- |
| [A Windows or Linux computer](#1-a-windows-or-linux-computer) | `CalTopo-TAK-Bridge-1.0.2.zip` | Its own password |
| [Docker, for any TAK Server](#2-docker-for-any-tak-server) | `CalTopo-TAK-Bridge-1.0.2-docker.zip`, or `git clone` | Its own password |
| [infra-TAK](#3-infra-tak) | `CalTopo-TAK-Bridge-1.0.2-infra-TAK.zip` | Your Authentik admin account |

### 1. A Windows or Linux computer

#### Windows

1. **Python.** On python.org's [Python Releases for Windows](https://www.python.org/downloads/windows/) page, choose **Windows installer (64-bit)** under the version you want. Don't use the Python install manager that the page offers first: it puts Python in your own user folders. In the installer, choose **Customize installation**, then on **Advanced Options** tick **Install Python 3.x for all users**. That puts it in Program Files, where only Administrators can change it.
2. **The bridge.** Unzip `CalTopo-TAK-Bridge-1.0.2.zip` and move the `CaltopoTakBridge` folder inside it to `C:\Program Files` (Windows asks for administrator permission). Don't put it in Downloads, on the Desktop or at the top of `C:\`, where every user can change a new folder until `-Setup` locks it. Windows runs the bridge from it at startup, so anything that could rename or replace the folder could put its own program in the bridge's place. `-Setup` and `-Install` refuse to run from a folder that isn't safe, and say why.
3. Open PowerShell with **Run as administrator**, go to `C:\Program Files\CaltopoTakBridge\deploy\windows`, and run these two commands, once each:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\CaltopoBridge.ps1 -Setup
   powershell -ExecutionPolicy Bypass -File .\CaltopoBridge.ps1 -Install
   ```

`-Setup` installs what the bridge needs, makes its settings folder (`C:\ProgramData\CaltopoTakBridge`), and asks you to choose a password for the setup page. `-Install` runs the bridge and the setup page in the background, from now on and every time Windows starts, with no windows to keep open. It asks whether other computers on the network may open the page, and puts a **CalTopo TAK Bridge** shortcut on the desktop.

The setup page opens at `https://localhost:8766`. Your browser will warn that the page's certificate isn't trusted. That is expected, because the page made its own certificate. `-Install` and `-Status` show its fingerprint (SHA-256): the certificate's details in the browser should show the same, and if they don't, don't type the password. Then follow [First steps on the setup page](#first-steps-on-the-setup-page).

The bridge and its page run as Windows' **Local Service** account, which has very few rights on the computer, and each runs with an ID of its own and only the one Windows right it needs, not the right to act as another account. So if a fault were ever found in the bridge or its page, it would give an attacker very little on the computer. `-Install` also makes Administrators the owner of the bridge's folder and its settings folder, and the bridge's folder changeable only by Administrators. Everyone else, including you when you're not running as administrator, can read it but not change it. `-Setup` only uses a Python installed for all users, because anything running as you could change a Python installed just for you.

**To update**, unzip the new release and copy its `CaltopoTakBridge` folder over this one (Windows asks for administrator permission, because only Administrators can change the folder). Then run `-Install` again from PowerShell opened with **Run as administrator**.

To try it without installing, `-Run` runs the bridge and the setup page together in one window (Ctrl+C stops both). The other actions are `-Status`, `-Restart` and `-Uninstall`. `Get-Help .\CaltopoBridge.ps1 -Detailed` lists them all.

#### Linux

Unzip `CalTopo-TAK-Bridge-1.0.2.zip` and run its install script with sudo:

```bash
unzip CalTopo-TAK-Bridge-1.0.2.zip
sudo sh CaltopoTakBridge/deploy/linux/caltopo-bridge.sh install
```

The script installs Python 3.11 or newer if the computer doesn't have it, puts the bridge in `/opt/caltopo-tak-bridge`, and asks you to choose a password for the setup page. It asks whether other computers on the network may open the page, and if you say yes and the computer's firewall (ufw or firewalld) is on, it opens the page's port, 8766, there. It then runs the bridge and the page in the background as two systemd services, `caltopo-tak-bridge` and `caltopo-tak-bridge-setup`, from now on and every time the computer starts.

The setup page opens at `https://localhost:8766`, or from another computer at `https://<computer name>:8766`. The script prints the page certificate's fingerprint (SHA-256) at the end: the certificate's details in the browser should show the same, and if they don't, don't type the password. Then follow [First steps on the setup page](#first-steps-on-the-setup-page).

The bridge and its page run as an account of their own, `caltopo-bridge`, which can't log in and has no other rights. Only root can change the bridge's code in `/opt/caltopo-tak-bridge`, and only that account can open its settings, certificates, saved passwords and logs in `/var/lib/caltopo-tak-bridge`. systemd locks both services down further: they can't change anything outside that folder, and get no extra system rights.

| What | Command |
| --- | --- |
| Is it running, and what did it say last? | `sudo sh /opt/caltopo-tak-bridge/deploy/linux/caltopo-bridge.sh status` |
| Restart the bridge program | `sudo sh /opt/caltopo-tak-bridge/deploy/linux/caltopo-bridge.sh restart` |
| Update | Unzip the new release and run its `install` command, as above. The settings are kept |
| Remove it | `sudo sh /opt/caltopo-tak-bridge/deploy/linux/caltopo-bridge.sh uninstall` (the settings in `/var/lib/caltopo-tak-bridge` are kept) |

### 2. Docker, for any TAK Server

This works on any Linux server with Docker, beside any TAK Server. On an infra-TAK server, [the infra-TAK version](#3-infra-tak) does all of this for you and signs in through Authentik.

```bash
git clone https://github.com/SECT0101/caltopo-tak-bridge.git
cd caltopo-tak-bridge
docker compose up -d --build
docker compose run --rm setup caltopo_tak_setup set-password -c /config/config.yaml
```

Instead of `git clone`, you can unzip `CalTopo-TAK-Bridge-1.0.2-docker.zip` and go into its `caltopo-tak-bridge` folder. `docker compose up` starts two containers: `bridge`, and `setup` for the setup page. They start again by themselves when the server restarts. The last command asks you to choose the setup page's password.

**Opening the setup page.** For safety the page only listens on the server itself, at `https://localhost:8766`. From your own computer, open an SSH tunnel to the server and leave it open while you use the page:

```bash
ssh -L 8766:127.0.0.1:8766 you@your-server
```

Then open `https://localhost:8766` in your browser. It warns that the page's certificate isn't trusted, which is expected, because the page made its own. Sign in and follow [First steps on the setup page](#first-steps-on-the-setup-page).

**Everyday commands**, from the `caltopo-tak-bridge` folder:

| What | Command |
| --- | --- |
| Is it running and healthy? | `docker compose ps` |
| What the bridge is saying | `docker compose logs -f bridge` |
| Update to the newest version | `git pull` (or unzip the new release over the folder), then `docker compose build --pull --no-cache` and `docker compose up -d` |
| Check the TAK connections | `docker compose exec bridge python -m caltopo_tak_bridge check-tak -c /config/config.yaml` |
| Back up the settings and certificates | `(umask 077; docker compose run --rm -T --entrypoint tar setup czf - -C /config . > caltopo-backup.tgz)` |
| Put a backup back (on a new server, run `docker compose up -d --build` first) | `docker compose stop`, then `docker compose run --rm --no-deps -T --entrypoint tar setup xzf - -C /config < caltopo-backup.tgz` and `docker compose up -d` |
| Stop it | `docker compose down` (the settings stay) |

Everything the bridge keeps (settings, certificates, saved passwords and logs) is in a Docker volume called `caltopo-tak-bridge_caltopo-data`, which only the containers can read. A backup holds the saved passwords too, so the command above makes it readable only by you. Keep it private. Outside Windows the saved passwords can't be encrypted with a computer key, which is why the volume is kept private.

Both containers are locked down. They run as an ordinary user, can't change anything outside their volume, get no extra system rights, and have limits on memory and on how much they can write to Docker's log. Docker checks each one's health: `docker compose ps` shows `healthy` when the bridge has reported in the last minute and the page answers.

#### Opening the setup page through a reverse proxy (optional)

Instead of an SSH tunnel, the page can have its own web address on the server, such as `caltopo.example.org`. With Caddy, the entry looks like this:

```
caltopo.example.org {
    reverse_proxy https://127.0.0.1:8766 {
        header_up Host {hostport}
        transport http {
            tls_insecure_skip_verify
        }
    }
}
```

`header_up Host {hostport}` passes the page's web address on to it. Without it, Caddy 2.11 and newer send `127.0.0.1:8766` in its place, and the page then refuses its own sign-in form, as if it came from another web site. `tls_insecure_skip_verify` turns off Caddy's check of the page's certificate, which the page made for itself. That is safe here only because Caddy and the page are on the same server, so the connection between them never leaves it. Then make a file called `.env` beside `docker-compose.yml` holding the line `SETUP_TRUSTED_PROXIES=172.16.0.0/12`, and run `docker compose up -d`. Without that, every visitor seems to come from Caddy, so five wrong passwords from anyone would lock everyone out.

The page is then on the internet behind its password. For a second lock, put it behind your single sign-on as well.

Don't publish the page by changing its port line to `"8766:8766"`. Docker opens such a port to the whole network and the internet, past the server's firewall (ufw).

### 3. infra-TAK

<p align="center"><img src="docs/screenshots/infra-tak.png" width="800" alt="The CalTopo Bridge page in infra-TAK's console"></p>

The infra-TAK version is a Marketplace app in infra-TAK's console, like Node-RED or TAK Portal. The console deploys it, shows its status and logs, starts, stops and updates it, and publishes its setup page at `https://caltopo.<your domain>` behind Authentik. You sign in to the page with your Authentik admin account, and it has no password of its own to remember.

1. Point a DNS name, `caltopo.<your domain>`, at the server, as for infra-TAK's other apps.
2. Copy `CalTopo-TAK-Bridge-1.0.2-infra-TAK.zip` to the infra-TAK server, then unzip it and run the installer:

   ```bash
   unzip -o CalTopo-TAK-Bridge-1.0.2-infra-TAK.zip
   sudo bash install-caltopo-bridge-infratak-1.0.2.sh
   ```

   It checks the server first, shows what it will do, and asks once. It adds the CalTopo Bridge to infra-TAK's console (three files, lines in its `app.py`, and a small script that keeps them there) and restarts the console. TAK Server and everything else keep running. It changes nothing if anything doesn't match what it expects.
3. In infra-TAK, open **Marketplace**, then **CalTopo Bridge**, and press **Deploy**. Deploy builds the bridge (a few minutes) and sets up `https://caltopo.<your domain>` in Caddy and Authentik.
4. Open `https://caltopo.<your domain>`, sign in with your Authentik admin account, and follow [First steps on the setup page](#first-steps-on-the-setup-page).

The CalTopo Bridge page in the console has **Start**, **Restart** and **Stop**, and **Update** and **Check**. Check asks this repository for its newest release, and Update installs it, with its log on the page. Its **Manual Update** box takes an update file instead (a release's Source code (tar.gz) file), for a server that can't reach GitHub. **Remove** stops and removes the containers, and takes its site out of Caddy and Authentik. The bridge's settings, maps and certificates are kept, so a new Deploy carries on where it left off.

- The installer works on any infra-TAK version the module fits. It checks first, and changes nothing if it doesn't fit.
- An infra-TAK update takes the `app.py` lines out, and a small script puts them back before the console starts. If the new infra-TAK is too different, infra-TAK runs without the module, the bridge itself keeps running, and the installer from a newer release brings the module back.
- If the Docker version already runs on the server, the installer stops it, and the infra-TAK version carries on with its settings, maps and certificates. If you made a Caddy entry for `caltopo.<your domain>` by hand, the installer asks you to take it out first. An Authentik application made by hand for that address is deleted, as part of the plan it asks you to accept.
- To take it out of infra-TAK: press **Remove** on its page, then run `sudo bash install-caltopo-bridge-infratak-1.0.2.sh --uninstall`.

More about how it fits into infra-TAK is in [deploy/infra-tak/README.md](deploy/infra-tak/README.md).

### First steps on the setup page

1. **TAK:** enter the TAK Server address (its domain name, the one your TAK users connect to) and port (usually 8089), load the certificate authority, then add a connection called `main` with the bridge's certificate. Press **Test the TAK connections**. If TAK Server's port 8089 uses a certificate from a public authority such as Let's Encrypt, the certificate authority can be left empty. On infra-TAK, TAK Portal can make the bridge's certificate: put it in the TAK groups it should reach.
2. **Maps:** add each map by its ID (the code after caltopo.com/m/), open it to choose what comes into TAK and what goes from TAK, and press **Save maps**.
3. **CalTopo (optional):** connect your own CalTopo account to send markers and drawings from TAK, or enter a Team service account.
4. **To CalTopo (optional):** turn on TAK users' positions and follow the checks at the top of that screen.
5. **Icons:** get the CalTopo icon set onto your TAK devices and CloudTAK (see [CalTopo icons in TAK](#caltopo-icons-in-tak)).

The bridge picks up changes made on these screens by itself within a few seconds. A few settings that are only in `config.yaml` (`logging`, `backoff` and `status_file`) are read when the bridge program starts: after changing one of those, start the program again (below). The Status screen's **Restart** button isn't enough for these. The Status screen has **Restart** and **Stop** buttons, and **Start** when it is stopped. Press Restart after changing the bridge's groups on the TAK Server, because TAK Server only applies groups when the bridge connects.

## What the installers change

| Version | What changes |
| --- | --- |
| Windows | `C:\Program Files\CaltopoTakBridge` (where you put it, with the bridge's own Python setup in `venv`), `C:\ProgramData\CaltopoTakBridge` (settings, certificates, saved passwords and logs), two startup tasks (**CalTopo TAK Bridge** and **CalTopo TAK Bridge Setup Page**), a desktop shortcut, and a firewall rule (**CalTopo TAK Bridge setup page**) only if you let other computers open the page. `-Uninstall` removes the tasks, the shortcut and the rule, and keeps the settings |
| Linux | `/opt/caltopo-tak-bridge` (the bridge, with its own Python setup), `/var/lib/caltopo-tak-bridge` (settings, certificates, saved passwords and logs), the account `caltopo-bridge`, two systemd services, Python from the system's own packages if it was missing, and the page's port in ufw or firewalld only if you let other computers open the page. `uninstall` removes the services, the program and the firewall opening, and keeps the settings and the account |
| Docker | The folder you cloned or unzipped, the image `caltopo-tak-bridge:local`, two containers and the volume `caltopo-tak-bridge_caltopo-data` |
| infra-TAK | In infra-TAK's folder: `modules/caltopo.py`, `templates/caltopo.html`, `static/logos/caltopo-bridge-logo.png` and about 190 lines in `app.py` (a copy of each is kept in `/root/caltopo-bridge-infratak-backup`). Deploy then adds the bridge's code in the console user's home folder (`caltopo-tak-bridge`), the same image, containers and volume as the Docker version, the site `caltopo.<your domain>` in Caddy, and an Authentik application **CalTopo Bridge** for Authentik admins |

## Changing settings while it runs

Everything saved on the setup page goes into `config.local.yaml`, beside `config.yaml`, and passwords go into `secrets.json`. The bridge notices a change within a few seconds. New maps and filters take effect straight away. New CalTopo or TAK settings, or a new TAK certificate, make the bridge reconnect by itself. The one time to press Restart is after a change on the TAK Server itself, such as the bridge's groups. Changes to `logging`, `backoff` or `status_file` in `config.yaml` need the bridge program itself started again: `-Restart` on Windows, the script's `restart` on Linux, `docker compose restart bridge` in Docker, or **Restart** on the CalTopo Bridge page in infra-TAK.

`config.yaml` holds the defaults for every map, with a comment on each setting. `config.example.yaml` is the starting copy.

## What each map can show

Each map has its own settings:

| Setting | Choices | Starts as |
| --- | --- | --- |
| Direction | Both ways, CalTopo to TAK only, TAK to CalTopo only | Both ways |
| TAK connection | Which certificate the map's items go out on | main (or your first connection, if none is called main) |
| Live tracks go out on | The same connection, or another one (for a tracks-only group) | The same |
| What comes into TAK | Markers, lines, areas, assignments, clues, live tracks, finished tracks | All but live tracks and finished tracks |
| Live tracks show | Position only, position with a short trail, or the whole track | Position with a short trail |
| Trail length | Minutes of trail behind a live track | 15 |
| Drop a live track after | Minutes with no report before it is taken off TAK | 15 |
| Only these folders / Never these folders | CalTopo folder names | All folders |
| Skip items unchanged for | Hours (0 = off) | Off |
| Live track dot color | A TAK team color, or a ground unit symbol | Cyan |
| Markers, lines and areas that TAK users draw | Send them to this map or not | Not sent |
| Taken from TAK connection | Which connection's TAK group they come from | The map's connection |
| Into the CalTopo folder | Folder name for items from TAK | From TAK |

How CalTopo items appear in TAK:

- **Markers** show with the same picture they have in CalTopo (see [CalTopo icons in TAK](#caltopo-icons-in-tak)). A marker named like `subject1 6155551234` (the SMS locator style) shows as a person with that phone number.
- **Lines and areas** keep their CalTopo color and width.
- **Assignments** show their number and status as the label (for example "A 12 - In progress"), colored by status: gray for draft, yellow for prepared, orange for in progress, green for completed. The details hold the operational period, team, priority, POD, frequencies and description. The colors can be changed in `config.yaml`.
- **Clues** show with the clue icon and their description.
- **Live tracks** are CalTopo app users, inReach, APRS and other trackers, plus any line in a folder whose name holds "live track" (as with the Node-RED flow). They show as a round dot in a TAK team color (cyan unless changed), like TAK users, at the latest position, with a trail if chosen.
- **Finished tracks** are recorded tracks that are no longer live.
- A line, area or track with more than 5,000 points is thinned evenly to 5,000 in TAK, and a name or description longer than 200 or 8,000 characters is cut short, so each message stays a size that TAK Server and phones can handle.

Every item keeps the same TAK ID for as long as it is on the map (`CalTopo-<map>-<item>`), so an edit replaces it in TAK rather than adding a copy. Items are sent again every two minutes so they don't go stale. That goes on while CalTopo can't be reached, so TAK keeps showing the map as it was when CalTopo last answered. If the bridge stops, they fade out of TAK after ten minutes (five for live tracks).

## CalTopo icons in TAK

The bridge comes with the CalTopo icon set: CalTopo's own marker pictures (380 symbols, plus each plain shape in CalTopo's 12 colors). With it, a CalTopo marker shows in TAK with the same picture it has in CalTopo. A plain dot or other shape whose title matches one of the Node-RED flow's keyword rules (for example "Road closed") gets that rule's TAK icon instead. Otherwise it gets the set's copy of the shape in the nearest of the 12 colors. A symbol the set doesn't have gets the nearest standard TAK icon.

Every TAK device that shows the maps, and CloudTAK, needs the icon set installed once. Without it, those markers don't show their picture. The setup page's **Icons** screen has four ways to get it there:

- **Download the icon set** and add it to CloudTAK (Iconsets, then Zip Upload), or import it in ATAK.
- **Download it as a data package**, to import in ATAK or share like any other data package.
- **Push to TAK Server.** The page pushes the data package to TAK Server, where it shows under Data Packages for the TAK groups of the connection you pick. The page asks TAK Server first whether it already has it, so pressing the button twice doesn't make a second copy. This uses TAK Server's web port (usually 8443) with that connection's certificate.
- **Send to a TAK user.** Type their callsign (the page offers the TAK users the bridge has heard lately). The page pushes the data package to TAK Server, then asks that user's ATAK to download and import it, the same way CloudTAK shares a data package. The user has to be connected, in a TAK group the connection reaches. Their device downloads it from the TAK Server address on the TAK screen, so that has to be the address TAK users connect to. CloudTAK doesn't receive data packages sent this way, so CloudTAK users use Zip Upload.

WinTAK hasn't been tried with the icon set.

To use the nearest standard TAK icons instead, as the Node-RED flow does unless its CalTopo icon set is turned on, uncheck the box at the top of the Icons screen (or set `caltopo_icons: false` under `tak:` in `config.yaml`).

## TAK users in CalTopo

The bridge can send the positions of TAK users to CalTopo through CalTopo's tracker link. This needs no Team account and no sign-in. Turn it on under **To CalTopo** on the setup page and choose who is sent: everyone the bridge sees, or only some callsigns or TAK teams. Each user is sent at most every 10 seconds when they move, and once a minute when they don't; both can be changed.

The bridge sees the TAK users whose positions TAK Server passes to its certificate's group, so the certificate needs to share a group with the people you want in CalTopo. A position that had already gone stale when it arrived, such as an old one TAK Server passes on when the bridge connects, isn't sent, so it can't show in CalTopo as where someone is now.

CalTopo only shows a user on a map that has a locator for them. To add one:

1. Open the map in CalTopo and choose **Add**, then **Locator**.
2. Pick **Live Track - Fleet, Email, Other**.
3. For the ID, type the user's locator ID from the To CalTopo screen. It is the bridge's connect key, a dash, and the callsign in capitals with spaces and symbols left out, for example `TAKQ7M2XP4R-ALPHA1`.
4. Give it a name and save.

Callsigns that differ only in spaces, symbols or capitals, such as `Alpha 1` and `ALPHA-1`, make the same locator ID. While both are reporting, only the one seen first is sent, so the CalTopo track doesn't jump between two people. The To CalTopo screen says who is left out. The same goes for one callsign on two devices at once.

Only the letters A to Z and the digits 0 to 9 count toward a locator ID. A callsign with none of them, such as one written only in another alphabet, can't be sent to CalTopo. The To CalTopo screen lists these callsigns. Add a letter A to Z or a digit to each one in TAK.

The bridge leaves its own locators out when it sends the map to TAK, so a TAK user doesn't show twice.

The connect key isn't a secret from anyone who can open your maps: it is the start of every locator's ID, which CalTopo shows to everyone who can view the map. Anyone who has it can send positions to your locators, and the bridge leaves those locators out of TAK as its own. So keep maps that have locators shared only with your team, not with anyone who has the link. If such a map was ever shared more widely, choose a new connect key on the To CalTopo screen and make the locators again.

## Items drawn in TAK to CalTopo

Markers, lines and areas that TAK users draw can go to a CalTopo map, and edits and deletes made in TAK follow. This needs:

1. **Your CalTopo account connected.** On the setup page's CalTopo screen, under "Connect your own CalTopo account", follow the four steps. They use CalTopo's device sign-in (the one CalTopo Desktop uses) to make a credential called "TAK bridge" for your own account. A free or paid account works and no Team account is needed. CalTopo doesn't document this way of connecting, so it could change. To cut the bridge off, press **Forget the saved CalTopo credential** on the CalTopo screen, and delete the credential under Your Account, Credentials, on caltopo.com.
2. **Edit rights on the map** for your account.
3. **On the Maps screen**, for that map: direction "Both ways" or "TAK to CalTopo only", and the box "Markers, lines and areas that TAK users draw" ticked. Choose which TAK connection they come from, and the CalTopo folder they go into ("From TAK" unless changed).

Circles, ellipses, arrows, routes, and range and bearing lines drawn in TAK aren't sent. Only items a TAK user made are sent. Items from feeds in the same TAK group, such as aircraft or satellites, are left out. If only some items should reach CalTopo, give the bridge a TAK connection in a group used just for that. The bridge remembers which CalTopo item came from which TAK item in `from-tak.json`, and never sends those items back into TAK. CalTopo has no undo, so be careful with deletes.

## When something goes wrong

- The **Status** screen on the setup page shows each TAK connection and each map, with its state and what is on TAK. The **Log** screen shows the newest log lines.
- If CalTopo can't be reached, the bridge waits a little longer between each try (5 seconds, 15 seconds, a minute, then 5 minutes) and never retries fast. Meanwhile TAK keeps showing each map as it was when CalTopo last answered, except live tracks, which still drop off after the map's "Drop a live track after" time (15 minutes unless changed). If CalTopo keeps turning TAK users' positions down, the bridge slows down the same way.
- If CalTopo turns the credential down for every map, the bridge stops itself, the same as pressing Stop, and the Status screen says why. It stays stopped, even if the computer or its container restarts, so a wrong secret isn't tried over and over. Fix it on the CalTopo screen: pressing **Save** or **Connect** there starts the bridge again by itself. If the credential is right, check the computer's clock (CalTopo turns down requests from a clock that is a few minutes off), then press **Start the bridge** on the Status screen.
- If the settings have a mistake typed into them, such as a word where a number goes, or `https://` in front of the TAK Server's name, the bridge waits and says which setting is wrong, in its log and on the setup page. It starts by itself once the mistake is fixed. If the log file can't be written, the bridge says so and logs to its window (in Docker, `docker compose logs bridge`; on Linux, `journalctl -u caltopo-tak-bridge`) instead.
- On Windows, saved passwords (the CalTopo credential and any certificate password) are locked to the computer they were saved on. If you move the settings to another computer, or to Linux or Docker, the bridge says so in its log and carries on without them. Enter them again on the setup page.
- If CalTopo keeps turning down items drawn in TAK (for example, when your account can't edit the map), the bridge doesn't send the same item again unchanged, and it waits longer between tries, as it does when CalTopo can't be reached.
- If the setup page says the settings can't be read, a mistake was typed into `config.yaml` or `config.local.yaml`. The page says which file and which line. The bridge keeps running with the settings it had until the mistake is fixed.
- When a TAK certificate (the bridge's own, or the server's certificate authority) runs out within 30 days, the Status screen and the log say so. TAK Server refuses an expired certificate, so load a new one on the TAK screen before then.
- When a TAK connection fails, the Status screen says why under that connection, and what to do: for example, a certificate TAK Server turns away, a certificate authority that doesn't match the server, or a port that doesn't use TLS. The TAK screen's **Test the TAK connections** button waits a few seconds after it connects, because TAK Server can turn a certificate away just after the connection opens.
- If the log says that Python 3.13 and newer check certificates more strictly, the TAK Server's certificate authority was made by older scripts. Set `strict_x509: false` under `tak:` in `config.yaml`.
- If TAK Server can't be reached, the bridge waits between tries the same way it does for CalTopo. A server that takes the connection and drops it straight away counts as a failed try too.
- If the network link to TAK Server dies without warning, the bridge notices within a few minutes and reconnects. If TAK Server stops taking what the bridge sends for 30 seconds, the bridge reconnects. After each reconnect it sends TAK the whole picture again.
- If TAK can't be reached after 20 tries in a row (about an hour and a half), the bridge stops with exit code 4. The Windows startup task, the Linux service and Docker all start it again.
- Only one bridge runs on one settings folder, because two would send everything twice. A second one, such as the `run` command typed while the bridge is already running, says so and stops with exit code 5. The one already running carries on.
- In Docker, `docker compose ps` shows whether each container is healthy, and `docker compose logs bridge` shows what the bridge said last.
- If the disk that holds the bridge's settings and logs fills up, the bridge keeps passing maps and positions between CalTopo and TAK, but it can't save anything or report to the setup page. The Status screen says the disk is full, and Docker shows the bridge as unhealthy. A certificate loaded meanwhile isn't saved, and the one in use stays as it was. Free some space, and everything catches up by itself.
- If building the Docker image stops with `Failed to fetch http://deb.debian.org`, the server can't reach Debian's servers. The image needs them for its security fixes, so let the server reach `deb.debian.org`, then build again.

## Commands

Run these with the bridge's own Python, which is in a different place in each version:

- **Windows:** `.\venv\Scripts\python.exe`, from the bridge's folder in PowerShell opened with **Run as administrator**. The settings file is `C:\ProgramData\CaltopoTakBridge\config.yaml`, so put that after `-c`.
- **Linux:** `sudo -u caltopo-bridge /opt/caltopo-tak-bridge/venv/bin/python -I` in place of `python`, from any folder, with `-c /var/lib/caltopo-tak-bridge/config.yaml`.
- **Docker and infra-TAK:** from the bridge's folder, put `docker compose exec bridge` in front of the `caltopo_tak_bridge` ones and `docker compose exec setup` in front of the `caltopo_tak_setup` ones, and use `-c /config/config.yaml`.

```
python -m caltopo_tak_bridge run           -c config.yaml   run the bridge
python -m caltopo_tak_bridge check-config  -c config.yaml   check the settings and certificates
python -m caltopo_tak_bridge list-maps     -c config.yaml   list your CalTopo maps and their IDs
python -m caltopo_tak_bridge check-caltopo -c config.yaml   read each chosen map once and say what would go to TAK
python -m caltopo_tak_bridge check-tak     -c config.yaml   connect to TAK once on each connection
python -m caltopo_tak_bridge print-cot     -c config.yaml map.json   show the TAK messages for a saved map file
python -m caltopo_tak_bridge set-secret    -c config.yaml CALTOPO_CREDENTIAL_SECRET   save a secret without the page
python -m caltopo_tak_bridge health        -c config.yaml   say whether the running bridge reported in the last minute
python -m caltopo_tak_setup  serve         -c config.yaml   run the setup page
python -m caltopo_tak_setup  set-password  -c config.yaml   choose the setup page's password
python -m caltopo_tak_setup  hash-password                  print a password's hash, for SETUP_PASSWORD_HASH in Docker's .env
```

## Security notes

- **The setup page's password** (Windows, Linux and Docker): after five wrong tries from one address, that address waits 15 minutes before it can try again. Passwords are checked one at a time, with a pause after a wrong one that grows when many come in, so guessing from many addresses at once is slow too, and an address you have signed in from before doesn't wait behind them. You are signed out after 30 minutes without use, after 12 hours in any case, and everywhere at once when the password is changed. Every sign-in, wrong password and lock-out is written to `logs/setup-page.log` in the settings folder (in Docker, also `docker compose logs setup`), with the address it came from.
- **The first password** can only be chosen on the computer the bridge runs on: at `https://localhost:8766` there, with `CaltopoBridge.ps1 -Setup` on Windows, with the install script on Linux, or with the `set-password` command in Docker.
- **Authentik on infra-TAK:** Caddy throws away any sign-in headers a visitor sends, and after Authentik lets someone through it hands the page their user name with a secret only Caddy and the console know. The page believes the name only with that secret, and only from Caddy.
- **No scripts on the page:** the page has no scripts and tells the browser to run none, so a name typed by a TAK user or written on a CalTopo map can't run as code on it.
- **Who can reach the page:** on Windows and Linux, the installer asks whether other computers on the network may open the page. Answer no, and the page listens on that computer only, whatever the firewall does. Answer yes, and it listens on the network too, behind its password, with a firewall opening for it (on Windows, a rule for private and domain networks). In Docker and on infra-TAK the page listens on the server itself only, and is reached through an SSH tunnel or Caddy.
- **Changing your Windows answer later:** remove the firewall rule (**CalTopo TAK Bridge setup page** in Windows Defender Firewall), or keep it and choose this computer only with the first command below; then run `-Install` again, from PowerShell opened with **Run as administrator** in the bridge's folder. The first command asks you to choose the page password again. On Linux, run the install script again and answer the question the other way.

  ```powershell
  .\venv\Scripts\python.exe -m caltopo_tak_setup set-password --listen 127.0.0.1 -c C:\ProgramData\CaltopoTakBridge\config.yaml
  powershell -ExecutionPolicy Bypass -File .\deploy\windows\CaltopoBridge.ps1 -Install
  ```
- **Limits:** a faulty or hostile TAK device can't flood CalTopo: at most 1,000 TAK users are followed, at most 10 positions a second go to CalTopo, and items drawn in TAK are written about 5 a second, with very large ones left out.
- **Files:** outside Windows, every file the bridge and its page make (settings, certificates, saved passwords, logs) can be read only by the account they run as. On Windows, the settings folder is owned by Administrators and open only to SYSTEM, Administrators, the bridge and its page (each by its own task ID, not every Local Service program) and the person who installed the bridge. If someone else made `C:\ProgramData\CaltopoTakBridge` before `-Setup`, `-Setup` stops and says so. So do `-Setup` and `-Install` if either folder holds a link to a folder elsewhere, which nothing the bridge does makes.
- **Exact versions:** every version installs exact versions of what the bridge needs, each checked against its hash, so a changed download can't slip in. The Docker image also takes in Debian's newest security fixes when it is built, and the update command under "Everyday commands" builds it from scratch so it takes in new ones. On infra-TAK, Update installs only a release whose name and code say the same version, and never an older one. `https://<page>/health` answers without a sign-in, for health checks, and says only that the page is up and its version.

To report a security problem, see [SECURITY.md](SECURITY.md). Please don't open a public issue for one.

## Repository layout

```
caltopo_tak_bridge/        # the bridge (Python, asyncio)
├── bridge.py              # follows the maps and runs everything else
├── caltopo.py             # CalTopo: signed requests, map changes, writes
├── mapping.py, icons.py   # CalTopo items to TAK messages, and their icons
├── icons.json             # CalTopo symbols to TAK icons (from the Node-RED flow)
├── tak.py, cot.py         # TAK Server connections, and TAK messages
├── positions.py           # TAK users' positions to CalTopo
├── fromtak.py             # items drawn in TAK to CalTopo
├── config.py, secrets.py  # settings, and saved passwords
└── iconsets/              # the CalTopo icon set (CalTopo's pictures)
caltopo_tak_setup/         # the setup page (aiohttp)
deploy/
├── windows/               # CaltopoBridge.ps1: setup and startup tasks on Windows
├── linux/                 # caltopo-bridge.sh: install as systemd services on Linux
└── infra-tak/             # the infra-TAK Marketplace module, its page and logo
installer/
├── install-infratak-head.sh   # the infra-TAK installer
├── infratak-caltopo.patch     # the lines it adds to infra-TAK's app.py
└── build.sh               # builds the three release downloads in dist/
Dockerfile, docker-compose.yml
requirements.lock          # the exact versions every version installs, with their hashes
config.example.yaml        # every setting, with a comment on each
tools/                     # test stand-ins for CalTopo and TAK Server, test certificates, and the icon set builder
tests/
docs/
├── README.TXT             # the install guide in each release download
├── screenshots/           # demo-data screenshots
├── logo.png               # the CalTopo TAK Bridge patch
└── social-preview.png     # link preview image
.github/
├── workflows/tests.yml    # runs the tests on Python 3.11, 3.13 and 3.14
└── FUNDING.yml            # Buy Me a Coffee (Sponsor button)
```

## Building from source

The bridge is Python 3.11 or newer. To run the tests, against `tools/mock_caltopo.py` (a stand-in for CalTopo that checks request signatures) and `tools/test_tak_receiver.py` (a stand-in for TAK Server's port 8089):

```bash
pip install -r requirements.txt pytest
python -m pytest tests
```

To build the three release downloads from the committed code:

```bash
bash installer/build.sh
```

This writes them to `dist/`. It downloads infra-TAK's `app.py` at the commit the infra-TAK installer is made for, to check that the patch fits it.

## Credits

- The CalTopo icon set is CalTopo's own marker pictures. The license below doesn't cover them
- The nearest-TAK-icon tables and keyword rules come from the Node-RED caltopo-streamer flow
- The infra-TAK module follows [infra-TAK](https://github.com/takwerx/infra-TAK)'s guide for module authors and copies the patterns of its own modules. infra-TAK is under the GNU AGPL-3.0

## Legal

The CalTopo TAK Bridge is an independent project, not affiliated with or endorsed by CalTopo LLC, the TAK Product Center or the infra-TAK project. CalTopo, SARTopo, ATAK, WinTAK and CloudTAK are names that belong to their owners, and are used here only to say what the bridge works with. Connecting your own CalTopo account uses a sign-in that CalTopo doesn't document, so it could stop working if CalTopo changes it. A CalTopo Team service account uses CalTopo's documented way in. Use it only with maps and TAK Servers you are authorized to use. A backup of its settings holds certificates and saved passwords: keep it as safe as the server. It doesn't replace official dispatch, mapping or alerting systems. You are responsible for complying with all applicable laws and policies.

## License

GNU GPL-3.0, see [LICENSE](LICENSE). Copyright (C) 2026 SECT0101.
