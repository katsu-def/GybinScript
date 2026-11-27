#!/usr/bin/env bash
# Command-line behavior that a .gbn test cannot check from the inside: --nstdu (also baked into
# compiled programs), the life cycle of #async threads, exit statuses, input() and what is
# refused at import time.   Usage:   GYBIN=/path/to/Gybin bash tests/Test_Cli.sh   (default: Gybin)
GYBIN="${GYBIN:-Gybin}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # before the cd below: this path may be relative
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cd "$WORK" || exit 1
passed=0; failed=0

check() {  # check "label" "expected substring" "actual text"
    if [[ "$3" == *"$2"* ]]; then passed=$((passed + 1)); else
        failed=$((failed + 1)); echo "FAIL  $1"; echo "      expected to contain: $2"; echo "      actual: $3"; fi
}
check_not() {  # check_not "label" "forbidden substring" "actual text"
    if [[ "$3" != *"$2"* ]]; then passed=$((passed + 1)); else
        failed=$((failed + 1)); echo "FAIL  $1"; echo "      must NOT contain: $2"; echo "      actual: $3"; fi
}

cat > needs_std.gbn <<'GBN'
func init() -> NULL
	$print("vec2:", $vec2(1, 2))
end
run
GBN
cat > plain.gbn <<'GBN'
func init() -> NULL
	$print("plain:", $len([1, 2, 3]))
end
run
GBN

# --nstdu ----------------------------------------------------------------------------------------
check     "stdutils is imported by default"            "vec2(x=1.0, y=2.0)"           "$($GYBIN needs_std.gbn 2>&1)"
check     "--nstdu removes it"                         "Variable not declared: vec2"  "$($GYBIN --nstdu needs_std.gbn 2>&1)"
check     "--nstdu can come after the script"          "Variable not declared: vec2"  "$($GYBIN needs_std.gbn --nstdu 2>&1)"
check     "builtins still work without stdutils"       "plain: 3"                     "$($GYBIN --nstdu plain.gbn 2>&1)"

# compilation: the flag is permanent in what is produced -----------------------------------------------
check     "--c --nstdu validates WITHOUT stdutils"     "Compilation skipped"          "$($GYBIN --c --nstdu --n bad needs_std.gbn 2>&1)"
$GYBIN --c --nstdu --n with_flag plain.gbn >/dev/null 2>&1
$GYBIN --c --n without_flag plain.gbn >/dev/null 2>&1
check     "compiled program carries --nstdu"           "--nstdu"                      "$(tail -n 1 with_flag 2>&1)"
check_not "a normal compile does not"                  "--nstdu"                      "$(tail -n 1 without_flag 2>&1)"
$GYBIN --fc --nstdu --n forced needs_std.gbn >/dev/null 2>&1
check     "forced compile is permanently stdutils-free" "Variable not declared: vec2" "$(./forced 2>&1)"
check     "...whatever the user passes at run time"    "Variable not declared: vec2"  "$(./forced --w 2>&1)"

# #async: what a .gbn test cannot see from the inside ------------------------------------------------------
cat > lifetime.gbn <<'GBN'
@use time
#async func late() -> NULL
	$_create_timer(0.2)
	$print("late thread finished after init() returned")
end
func init() -> NULL
	$late()
	$print("init is over")
end
run
GBN
out="$($GYBIN lifetime.gbn 2>&1)"; code=$?
check     "the program stays alive while async code runs"  "late thread finished after init() returned" "$out"
check     "...and ends normally afterwards"                "0"                                         "$code"

cat > failing.gbn <<'GBN'
@use time
#async func boom() -> NULL
	var x: int = $int("not a number")
end
#async func fine() -> NULL
	$_create_timer(0.1)
	$print("the other thread kept running")
end
func init() -> NULL
	$boom()
	$fine()
	$print("main goes on")
end
run
GBN
out="$($GYBIN failing.gbn 2>&1)"; code=$?
check     "an error in an async function is reported"      "invalid literal for int()"                 "$out"
check     "the rest of the program keeps going"            "the other thread kept running"             "$out"
check     "...but the exit status is 1"                    "1"                                         "$code"

cat > quitter.gbn <<'GBN'
@use time
#async func quitter() -> NULL
	$_create_timer(0.05)
	$exit(3)
end
func init() -> NULL
	$quitter()
	$_create_timer(3)
	$print("must not print")
end
run
GBN
out="$($GYBIN quitter.gbn 2>&1)"; code=$?
check     "exit() from a thread ends the whole program"    "3"                                         "$code"
check_not "...immediately"                                 "must not print"                            "$out"

# input ------------------------------------------------------------------------------------------------------------
cat > keyinput.gbn <<'GBN'
func init() -> NULL
	var key: str = $input("go? ", $auto_intro=true)
	$print("got:", $key, "length", $len($key))
end
run
GBN
check     "auto_intro takes one character (no terminal: first of the stream)" "got: y length 1" "$(printf 'yes\n' | $GYBIN keyinput.gbn 2>&1)"
cat > asyncinput.gbn <<'GBN'
@use time
var typed: str = ""
func ask() -> NULL
	$typed = $input("")
end
func init() -> NULL
	#async $ask()
	var n: int = 0
	while $typed == ""
		$n += 1
		$_create_timer(0.01)
	end
	$print("flow kept running:", $n > 3, "| got:", $typed)
end
run
GBN
check     "an async input does not stop the flow"          "flow kept running: True | got: hello"     "$( (sleep 0.4; echo hello) | $GYBIN asyncinput.gbn 2>&1)"

# #reserved enums / events cannot be imported ----------------------------------------------------------------
cp "$HERE/fixtures/fix_private.gbn" .
printf '@from fix_private.gbn @use $$Hidden\nfunc init() -> NULL\n\t$print("no")\nend\nrun\n' > import_hidden_enum.gbn
printf '@from fix_private.gbn @use $$hidden_event\nfunc init() -> NULL\n\t$print("no")\nend\nrun\n' > import_hidden_event.gbn
printf '@from fix_private.gbn @use $$Shared, $$shared_event\nfunc init() -> NULL\n\t$print("shared ok", $Shared.Y)\nend\nrun\n' > import_shared.gbn
check     "a #reserved enum cannot be imported"            "it is declared #reserved"                  "$($GYBIN import_hidden_enum.gbn 2>&1)"
check     "a #reserved event cannot be imported"           "it is declared #reserved"                  "$($GYBIN import_hidden_event.gbn 2>&1)"
check     "public ones can"                                "shared ok 1"                               "$($GYBIN import_shared.gbn 2>&1)"

echo "CLI tests: $passed passed, $failed failed"
[ "$failed" -eq 0 ]
