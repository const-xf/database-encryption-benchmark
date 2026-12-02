#!/usr/bin/env bash
# usage: ./logrun.sh 'what you did'
echo "- $(date '+%Y-%m-%d %H:%M') [$(git rev-parse --short HEAD 2>/dev/null)] $*" >> results/run_log.md
