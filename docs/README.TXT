CalTopo TAK Bridge 1.0.2
========================

Keeps TAK showing what is on your CalTopo (or SARTopo) maps, and puts TAK
users and what they draw on those maps. Markers, lines, areas, assignments,
clues and live tracks appear in ATAK, WinTAK and CloudTAK with CalTopo's own
pictures, and change or disappear when they change in CalTopo.

The bridge comes in three versions. Each is the same bridge with the same
setup page; they differ in how they are installed, updated and signed in to.

  1. A Windows or Linux computer   CalTopo-TAK-Bridge-1.0.2.zip
  2. Docker, for any TAK Server    CalTopo-TAK-Bridge-1.0.2-docker.zip
  3. infra-TAK (Marketplace app)   CalTopo-TAK-Bridge-1.0.2-infra-TAK.zip

NEEDS
  - A CalTopo map that anyone with the link can view (no CalTopo account is
    needed for that). To send markers and drawings from TAK to CalTopo:
    your own CalTopo account with edit rights on the map, or a CalTopo Team
    service account.
  - A client certificate for the bridge from your TAK Server (.p12, or .pem
    and .key), and the server's certificate authority (truststore .p12, or
    .pem).
  - Windows: Python 3.11 or newer, installed for all users.
  - Linux: systemd, and Ubuntu, Debian or Raspberry Pi OS 64-bit (tried on
    Ubuntu 22.04 and 24.04 and Debian 12), or Fedora, Rocky, Alma or RHEL
    (not tried yet).
  - Docker: a Linux server with Docker Engine and its Compose plugin.
  - infra-TAK: infra-TAK with Authentik, and a DNS name
    caltopo.<your domain> pointing at the server.


1. A WINDOWS OR LINUX COMPUTER  (CalTopo-TAK-Bridge-1.0.2.zip)
------------------------------------------------------------

WINDOWS
1. Install Python from python.org: choose "Windows installer (64-bit)",
   then Customize installation, and on Advanced Options tick "Install
   Python 3.x for all users". Don't use the Python install manager.
2. Unzip, and move the CaltopoTakBridge folder to C:\Program Files.
3. Open PowerShell with "Run as administrator", go to
   C:\Program Files\CaltopoTakBridge\deploy\windows and run, once each:
     powershell -ExecutionPolicy Bypass -File .\CaltopoBridge.ps1 -Setup
     powershell -ExecutionPolicy Bypass -File .\CaltopoBridge.ps1 -Install
   -Setup asks you to choose the setup page's password. -Install runs the
   bridge and its page in the background, now and at every startup.
4. Open https://localhost:8766 (or the desktop shortcut) and sign in.

Update: copy the new CaltopoTakBridge folder over this one, then run
-Install again. Remove: -Uninstall (the settings are kept).

LINUX
1. Unzip, and run the install script with sudo:
     unzip CalTopo-TAK-Bridge-1.0.2.zip
     sudo sh CaltopoTakBridge/deploy/linux/caltopo-bridge.sh install
   It installs Python if needed, asks you to choose the setup page's
   password, and asks whether other computers may open the page.
2. Open https://localhost:8766 (or https://<computer name>:8766) and sign
   in.

Update: unzip the new release and run its install command the same way.
Status, restart and remove:
  sudo sh /opt/caltopo-tak-bridge/deploy/linux/caltopo-bridge.sh status
  sudo sh /opt/caltopo-tak-bridge/deploy/linux/caltopo-bridge.sh restart
  sudo sh /opt/caltopo-tak-bridge/deploy/linux/caltopo-bridge.sh uninstall
  (uninstall keeps the settings in /var/lib/caltopo-tak-bridge)


2. DOCKER, FOR ANY TAK SERVER  (CalTopo-TAK-Bridge-1.0.2-docker.zip)
-------------------------------------------------------------------

1. Unzip on the server and go into the folder:
     unzip CalTopo-TAK-Bridge-1.0.2-docker.zip
     cd caltopo-tak-bridge
2. Build and start it, then choose the setup page's password:
     docker compose up -d --build
     docker compose run --rm setup caltopo_tak_setup set-password \
       -c /config/config.yaml
3. The page listens on the server only. From your own computer, open an
   SSH tunnel and leave it open while you use the page:
     ssh -L 8766:127.0.0.1:8766 you@your-server
   Then open https://localhost:8766 and sign in.

Update: unzip the new release over the folder, then
  docker compose build --pull --no-cache
  docker compose up -d
Stop: docker compose down (the settings stay in the volume
caltopo-tak-bridge_caltopo-data).


3. INFRA-TAK  (CalTopo-TAK-Bridge-1.0.2-infra-TAK.zip)
-----------------------------------------------------

1. Point caltopo.<your domain> at the server.
2. Copy the zip to the infra-TAK server, unzip it and run the installer:
     unzip -o CalTopo-TAK-Bridge-1.0.2-infra-TAK.zip
     sudo bash install-caltopo-bridge-infratak-1.0.2.sh
   It checks the server first, shows what it will do, and asks once. It
   adds CalTopo Bridge to infra-TAK's console and restarts the console.
   TAK Server keeps running.
3. In infra-TAK: Marketplace, then CalTopo Bridge, then Deploy.
4. Open https://caltopo.<your domain> and sign in with your Authentik admin
   account.

Update: the Update button on the CalTopo Bridge page in infra-TAK.
After an infra-TAK update it comes back by itself. If the new infra-TAK is
too different, infra-TAK runs without it: run the installer from a newer
release.
Remove: press Remove on that page, then
  sudo bash install-caltopo-bridge-infratak-1.0.2.sh --uninstall


FIRST STEPS ON THE SETUP PAGE
  1. TAK: the TAK Server address and port (usually 8089), the certificate
     authority, and a connection called main with the bridge's
     certificate. Press "Test the TAK connections".
  2. Maps: add each map by its ID (the code after caltopo.com/m/), choose
     what comes into TAK and what goes from TAK, and press "Save maps".
  3. CalTopo (optional): connect your own CalTopo account, to send
     markers and drawings from TAK.
  4. To CalTopo (optional): send TAK users' positions to CalTopo.
  5. Icons: get the CalTopo icon set onto your TAK devices and CloudTAK.

WHAT THE INSTALLERS CHANGE
  Windows    C:\Program Files\CaltopoTakBridge, the settings in
             C:\ProgramData\CaltopoTakBridge, two startup tasks, a desktop
             shortcut, and a firewall rule only if you allow other
             computers
  Linux      /opt/caltopo-tak-bridge, the settings in
             /var/lib/caltopo-tak-bridge, the account caltopo-bridge, two
             systemd services, and a firewall opening only if you allow
             other computers
  Docker     the folder, the image caltopo-tak-bridge:local, two
             containers and the volume caltopo-tak-bridge_caltopo-data
  infra-TAK  three files and about 190 lines in infra-TAK's console (a copy
             of each is kept in /root/caltopo-bridge-infratak-backup).
             Deploy adds the same containers and volume as Docker, the site
             caltopo.<your domain> in Caddy, and an Authentik application
             "CalTopo Bridge" for Authentik admins

LEGAL
Use the bridge only with maps and TAK Servers you are authorized to use.
A backup of its settings holds certificates and saved passwords: keep it
as safe as the server. It doesn't replace official dispatch, mapping or
alerting systems. You are responsible for complying with all applicable
laws and policies. Not affiliated with or endorsed by CalTopo LLC, the TAK
Product Center or the infra-TAK project. The pictures in the CalTopo icon
set are CalTopo's, and the license doesn't cover them.

License: GNU GPL-3.0. Copyright (c) 2026 SECT0101.
Source: github.com/SECT0101/caltopo-tak-bridge
