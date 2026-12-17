# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The unit names a distribution keeps for itself, as data.

They are the services of systemd, of the distributions Noust installs on and of the programs it
drives, without ``.service``. Whether one is installed on this server does not matter: a file of that
name in ``/etc/systemd/system`` is the unit the day its package arrives. The ones systemd has are
listed whole and not by their prefix, so that ``systemd.example.com`` stays the name of an application.

No list holds the packages of an operator's own: ``ServiceManager.create_service`` looks at the
machine and refuses a unit that exists there.
"""

from __future__ import annotations

_SYSTEMD = """
    ask-password-console ask-password-wall backlight battery-check binfmt
    boot-check-no-failures boot-random-seed boot-update bsod confext coredump creds exit
    firstboot fsck fsck-root fsckd growfs growfs-root halt hibernate hibernate-resume homed
    homed-activate hostnamed hwdb-update hybrid-sleep importd initctl journal-catalog-update
    journal-flush journal-gatewayd journal-remote journal-upload journald kexec localed logind
    machine-id-commit machined modules-load mountfsd network-generator networkd
    networkd-persistent-storage networkd-wait-online nspawn nsresourced oomd pcrextend pcrfs
    pcrfs-root pcrlock-file-system pcrlock-firmware-code pcrlock-firmware-config
    pcrlock-machine-id pcrlock-make-policy pcrlock-secureboot-authority
    pcrlock-secureboot-policy pcrmachine pcrphase pcrphase-initrd pcrphase-sysinit portabled
    poweroff pstore quotacheck random-seed reboot remount-fs repart resolved rfkill
    soft-reboot storagetm suspend suspend-then-hibernate sysctl sysext sysupdate
    sysupdate-reboot sysusers time-wait-sync timedated timesyncd tmpfiles-clean tmpfiles-setup
    tmpfiles-setup-dev tmpfiles-setup-dev-early tpm2-setup tpm2-setup-early
    udev-load-credentials udev-settle udev-trigger udevd update-done update-utmp
    update-utmp-runlevel user-sessions userdbd vconsole-setup volatile-root zram-setup
"""

_PROGRAMS = """
    accounts-daemon acpid apache2 apparmor apport apt-daily apt-daily-upgrade apt-news atd
    auditd autovt avahi-daemon bind9 bluetooth caddy certbot certbot-renew chrony chronyd
    clickhouse-server cloud-config cloud-final cloud-init cloud-init-local cloudflared
    console-getty console-setup container-getty containerd cron crond crowdsec cups dbus
    dbus-broker debug-shell display-manager dm-event dnf-automatic dnf-makecache docker
    dovecot dpkg-db-backup dracut-shutdown earlyoom emergency esm-cache exim4 fail2ban
    firewalld fstrim fwupd gdm gdm3 getty getty-static gssproxy haveged httpd hwclock
    initrd-cleanup initrd-switch-root ip6tables iptables irqbalance iscsi iscsid
    keyboard-setup kmod kmod-static-nodes knot ldconfig libvirtd lightdm logrotate
    lvm2-monitor lxd man-db mariadb mdmonitor memcached modprobe mongod mongodb motd-news
    multipathd mysql mysqld named named-chroot netfilter-persistent networkd-dispatcher
    networking networkmanager nfs-server nftables nginx nscd ntp ntpd ntpsec nvmf-autoconnect
    open-iscsi open-vm-tools openvpn packagekit php-fpm plymouth podman polkit pollinate
    postfix postgresql procps qemu-guest-agent quotaon rc-local redis redis-sentinel
    redis-server rescue resolvconf rng-tools rngd rpc-statd rpcbind rsync rsyncd rsyslog
    selinux-autorelabel serial-getty smartd smartmontools snapd ssh sshd sssd sudo syslog
    system-update-cleanup thermald tuned ua-timer udev udisks2 ufw unattended-upgrades unbound
    user user-runtime-dir uuidd valkey valkey-server vsftpd x11-common zfs-mount
"""

#: The names, in lower case, as an application's name is.
SYSTEM_UNITS: frozenset[str] = frozenset(
    {"systemd", *_PROGRAMS.split(), *(f"systemd-{unit}" for unit in _SYSTEMD.split())}
)
