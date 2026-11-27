#!/usr/bin/env bash
declare -a items=(a b c)
function bash_upper { echo "$1" | tr a-z A-Z; }
bash_count() { echo "${#items[@]}"; }
