#!/bin/sh
#
# Capture a command stream without hiding its result.  The EXIT caller prints
# a verdict because errexit can stop a script before its normal epilogue.

QUIET_LIMIT=30

quiet_begin() {
    QUIET_LOG=$1
    QUIET_STATUS=0
    QUIET_FAILED_LABELS=""
    mkdir -p "$(dirname "$QUIET_LOG")"
    : >"$QUIET_LOG"
    echo "full log: $QUIET_LOG"
}

# Runs a command with its output shown and appended to a log; QUIET_TEE_STATUS
# is the command's status, not tee's.
quiet_tee() {
    quiet_tee_status_file="$1.$$.status"
    quiet_tee_log=$1
    shift
    { if "$@"; then echo 0 >"$quiet_tee_status_file"; else echo $? >"$quiet_tee_status_file"; fi; } 2>&1 |
        tee -a "$quiet_tee_log"
    QUIET_TEE_STATUS=$(cat "$quiet_tee_status_file")
    rm -f "$quiet_tee_status_file"
}

quiet_run() {
    quiet_label=$1
    shift
    printf '== %s ==\n' "$quiet_label" >>"$QUIET_LOG"

    if [ "${VERBOSE:-0}" -eq 1 ]; then
        printf '== %s ==\n' "$quiet_label"
        quiet_tee "$QUIET_LOG" "$@"
        quiet_rc=$QUIET_TEE_STATUS
    elif "$@" >>"$QUIET_LOG" 2>&1; then
        quiet_rc=0
    else
        quiet_rc=$?
    fi

    quiet_record "$quiet_label" "$quiet_rc"
    return "$quiet_rc"
}

# Counts a labelled step's status: a nonzero one fails the run and names the
# step's section of the log in the verdict.
quiet_record() {
    [ "$2" -ne 0 ] || return 0
    QUIET_STATUS=$2
    QUIET_FAILED_LABELS="${QUIET_FAILED_LABELS}${QUIET_FAILED_LABELS:+
}$1"
}

QUIET_ERROR_PATTERN='FAILED:|error:|undefined reference to|out of memory|cannot allocate|CMake Error|ninja: error|^  FAIL |:FAIL: |:FAIL$|^check_stack_usage: [0-9]+ function\(s\) exceed|^  NEW |^  GREW |AssertionError|^ *File "|^FAIL:|^ERROR:'

# A caller whose stream carries expected failure text from passing tests
# (fixtures, error-path assertions) narrows QUIET_ERROR_PATTERN to its own
# failure headers before quiet_end.
quiet_error_lines() {
    grep -aE "$QUIET_ERROR_PATTERN" "$QUIET_LOG" | head -n "$QUIET_LIMIT" || true
}

quiet_failed_sections() {
    printf '%s\n' "$QUIET_FAILED_LABELS" | while IFS= read -r quiet_label; do
        [ -n "$quiet_label" ] || continue
        # The label's header, then the end of its own output: the next section's header is not part of it. The
        # header goes through the environment, which awk reads without escapes (-v would turn \x into an escape).
        printf '== %s ==\n' "$quiet_label"
        QUIET_HEADER="== $quiet_label ==" awk 'inside && /^== / { exit } inside { print }
            $0 == ENVIRON["QUIET_HEADER"] { inside = 1 }' "$QUIET_LOG" | tail -n "$QUIET_LIMIT"
    done
}

quiet_end() {
    quiet_label=$1
    quiet_status=${2:-$QUIET_STATUS}
    [ "$quiet_status" -eq 0 ] || QUIET_STATUS=$quiet_status

    if [ "$QUIET_STATUS" -eq 0 ]; then
        echo "ok $quiet_label${QUIET_SUMMARY:+: $QUIET_SUMMARY}"
    else
        echo "FAIL $quiet_label${QUIET_SUMMARY:+: $QUIET_SUMMARY}"
        quiet_errors=$(quiet_error_lines)
        if [ -n "$quiet_errors" ]; then
            printf '%s\n' "$quiet_errors" | sed 's/^/  /'
        fi
        quiet_failed_sections | sed 's/^/  /'
        if [ -z "$quiet_errors" ] && [ -z "$QUIET_FAILED_LABELS" ]; then
            tail -n "$QUIET_LIMIT" "$QUIET_LOG" | sed 's/^/  /'
        fi
    fi
    return "$QUIET_STATUS"
}
