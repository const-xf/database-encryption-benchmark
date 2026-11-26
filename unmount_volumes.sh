#!/usr/bin/env bash
set -e
sudo umount /mnt/encdb
sudo cryptsetup close encdb
sudo umount /mnt/plaindb
