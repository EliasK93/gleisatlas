#!/bin/bash
# Sets up a fresh Ubuntu 24.04 server for Gleisatlas (docs/server.md): run once as root from a copy
# of the repo's server/ folder; safe to run again (later as `sudo bash setup.sh`).
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
USER_NAME=gleisatlas
SRV=/srv/gleisatlas
# Docker's release signing key, as published by Docker
DOCKER_KEY=9DC858229FC7DD38854AE2D88D81803C0EBFCD88

step() { printf '\n== %s\n' "$*"; }

[ "$(id -u)" -eq 0 ] || { echo "run as root (or with sudo)" >&2; exit 1; }

step "Time zone Europe/Berlin (logs and the 05:30 reboot in local time)"
timedatectl set-timezone Europe/Berlin

step "Packages"
apt-get update
apt-get install -y ca-certificates curl gnupg unattended-upgrades

step "Docker Engine and the compose plugin from Docker's apt repository"
if [ ! -f /etc/apt/sources.list.d/docker.sources ]; then
	install -m 0755 -d /etc/apt/keyrings
	curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
	if ! gpg --show-keys --with-colons /etc/apt/keyrings/docker.asc | grep -q "^fpr:*$DOCKER_KEY:"; then
		rm /etc/apt/keyrings/docker.asc
		echo "the downloaded Docker key is not $DOCKER_KEY, stopped" >&2
		exit 1
	fi
	chmod a+r /etc/apt/keyrings/docker.asc
	cat >/etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
	apt-get update
fi
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

step "User $USER_NAME with root's SSH key, in the sudo and docker groups"
id "$USER_NAME" >/dev/null 2>&1 || adduser --disabled-password --gecos "" "$USER_NAME"
usermod -aG sudo,docker "$USER_NAME"
KEYS=/home/$USER_NAME/.ssh/authorized_keys
if [ ! -s "$KEYS" ] && [ -s /root/.ssh/authorized_keys ]; then
	install -d -m 700 -o "$USER_NAME" -g "$USER_NAME" "/home/$USER_NAME/.ssh"
	install -m 600 -o "$USER_NAME" -g "$USER_NAME" /root/.ssh/authorized_keys "$KEYS"
fi
if passwd -S "$USER_NAME" | grep -q " P "; then
	echo "sudo password already set"
elif [ -t 0 ]; then
	echo "Choose the sudo password for $USER_NAME (needed for sudo):"
	passwd "$USER_NAME"
else
	echo "no terminal: set the sudo password later with: passwd $USER_NAME"
fi

step "2 GB swap file, swappiness 10"
if ! swapon --show=NAME --noheadings | grep -qx /swapfile; then
	[ -f /swapfile ] || fallocate -l 2G /swapfile
	chmod 600 /swapfile
	# a new file, or one left by an interrupted run, has no swap signature yet
	swapon /swapfile 2>/dev/null || { mkswap /swapfile && swapon /swapfile; }
fi
grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
echo 'vm.swappiness=10' >/etc/sysctl.d/90-gleisatlas.conf
sysctl -p /etc/sysctl.d/90-gleisatlas.conf

step "Security updates every day, a reboot at 05:30 when one needs it"
cat >/etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
cat >/etc/apt/apt.conf.d/52gleisatlas <<'EOF'
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "05:30";
EOF

step "Journal kept for 30 days (the privacy page names this period)"
# journald deletes only whole files, so a new file each day keeps the oldest entry near 30 days
install -d /etc/systemd/journald.conf.d
cat >/etc/systemd/journald.conf.d/gleisatlas.conf <<'EOF'
[Journal]
MaxRetentionSec=30day
MaxFileSec=1day
SystemMaxUse=1G
EOF
systemctl restart systemd-journald

step "Folders and the env file"
install -d -m 755 -o "$USER_NAME" -g "$USER_NAME" "$SRV" "$SRV/data" "$SRV/releases"
if [ ! -f "$SRV/env" ]; then
	install -m 600 -o "$USER_NAME" -g "$USER_NAME" /dev/null "$SRV/env"
	printf '%s=\n' DB_CLIENT_ID DB_API_KEY HC_COLLECTOR HC_NIGHTLY HC_SITE >"$SRV/env"
fi
# sudoedit refuses a file in a folder its user can write, and the file is gleisatlas's own anyway
echo "fill it in as $USER_NAME, without sudo: nano $SRV/env"

step "Timers for collector, nightly job and site check"
install -m 644 "$HERE"/systemd/gleisatlas-* /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now gleisatlas-collector.timer gleisatlas-nightly.timer gleisatlas-sitecheck.timer

step "SSH: keys only, no root login"
HARDEN=/etc/ssh/sshd_config.d/01-gleisatlas.conf
if [ -f "$HARDEN" ]; then
	echo "already set"
elif [ ! -s "$KEYS" ]; then
	echo "$KEYS is missing or empty: root login and passwords stay on" >&2
	exit 1
else
	echo "Before this step, open a second window and check that this works without a password:"
	echo "  ssh -i <your key> $USER_NAME@<this server>"
	echo "and in that login that sudo takes the password (root is out of reach without it):"
	echo "  sudo -v"
	answer=""
	[ -t 0 ] && read -r -p "Type yes once both work: " answer || true
	if [ "$answer" = yes ]; then
		# first match wins in sshd, and 01- sorts before the cloud image's 50-cloud-init.conf
		printf '%s\n' "PermitRootLogin no" "PasswordAuthentication no" \
			"KbdInteractiveAuthentication no" >"$HARDEN"
		sshd -t || { rm "$HARDEN"; exit 1; }
		systemctl try-reload-or-restart ssh
		echo "done: root login and passwords are off"
	else
		echo "skipped: root login and passwords stay on until this script runs again"
	fi
fi

step "Done"
echo "Next: as $USER_NAME, nano $SRV/env (no sudo); then server.py data and server.py deploy from the PC."
