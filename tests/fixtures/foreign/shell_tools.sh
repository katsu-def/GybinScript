#!/bin/sh
sh_greet() { echo "hi $1"; }
sh_add() { echo $(( $1 + $2 )); }
sh_fails() { echo "oops" >&2; return 3; }
