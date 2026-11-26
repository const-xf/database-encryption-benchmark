#!/usr/bin/env bash
set -e
sudo mount -o loop /data/plain.img /mnt/plaindb
sudo cryptsetup open /data/encrypt.img encdb
sudo mount /dev/mapper/encdb /mnt/encdb
