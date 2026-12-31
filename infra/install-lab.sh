#!/bin/sh
# Only for a fresh, dedicated Intel Ubuntu test host. See infra/README.md.
set -eu
root=/opt/blood-sandbox
(cd .build/linux && sha256sum -c guest.sha256)
sudo -n install -d -m 0755 "$root"
sudo -n install -d -m 0700 "$root/jails" "$root/jails/firecracker"
sudo -n install -m 0755 .build/linux/jailer .build/linux/firecracker "$root/"
sudo -n install -m 0644 .build/linux/Image .build/linux/initramfs.gz .build/linux/profile pkg/firecracker/launch.py "$root/"
while read -r pack; do
    case "$pack" in base|blood|python|node|bash|browser|pdf) ;; *) exit 1 ;; esac
    sudo -n install -m 0644 ".build/linux/$pack.sqfs" "$root/"
done < .build/linux/profile
install -m 0755 .build/linux/blood-sandbox .build/blood-sandbox
sudo -n modprobe kvm_intel
sudo -n usermod -aG kvm ubuntu
"$root/firecracker" --version
"$root/jailer" --version
