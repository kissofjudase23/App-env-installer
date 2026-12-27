#!/bin/bash

set -Eeuo pipefail

function on_error() {
    echo "Error: '${BASH_COMMAND}' failed with exit code $1 (install.sh line $2)" >&2
    if [[ -n "${CURRENT_STEP}" ]]; then
        echo "Error: step ${CURRENT_STEP} failed" >&2
    fi
}
trap 'on_error $? ${LINENO}' ERR

UPGRADE=0
# Space-separated groups: run only these (--only), or the default ones without --skip and with --with
ONLY=""
SKIP=""
WITH=""
# Only show the packages (--list), or also the steps and what install.py would do (--dry-run)
LIST=0
DRY_RUN=0
# Also write the output to this file (--log)
LOG_FILE=""
# How the groups differ from the default ones, as saved by the menu, e.g. " -ai +cloud"
CHOICE=""
CHOICE_FILE="${HOME}/.config/app-env-installer/groups"
# The groups of packages/catalog.txt with something for this OS (read_catalog); GROUP_WHEN is
# "optional" or empty
GROUP_IDS=()
GROUP_TITLES=()
GROUP_WHEN=()
# Its items without those that this OS does not install; ITEM_GROUPS has indexes into GROUP_IDS
ITEM_GROUPS=()
ITEM_NAMES=()
ITEM_DESCS=()
ITEM_SOURCES=()
# Its installed version, "-" when that is unknown, empty when it is missing (read_versions)
ITEM_VERSIONS=()
# The groups of this run and the sources of their packages, each between spaces
RUN_GROUPS=" "
RUN_SOURCES=" "
# "function|Title" steps plan_steps picks for main
STEPS=()
# "[i/N] Title" of the step run_steps is in, for on_error and on_exit
CURRENT_STEP=""
# When that step started, and the seconds each step before it took
STEP_START=0
STEP_SECONDS=()
# Set once setup_brew has run
BREW_READY=0
# The background Go tools build (start_go_tools) and its output
GO_TOOLS_PID=""
GO_TOOLS_LOG=""

# Minimum versions and install locations
UBUNTU_MIN_VERSION="24.04"
# Read by detect_os; tests point it at a fixture
OS_RELEASE="/etc/os-release"
# Suite for vendor apt repos that have not published this Ubuntu's codename yet
APT_SUITE_FALLBACK="noble"
# The signing keys of those repos; tests point it at a fixture
APT_KEYRING_DIR="/etc/apt/keyrings"
AWS_CLI_ROOT="/usr/local/aws-cli"
# Where casks put their apps; tests point it at a fixture
APPS_DIR="/Applications"
GO_MIN_VERSION="1.21"
GO_ROOT="/usr/local/go"
FZF_MIN_VERSION="0.63"
NVIM_MIN_VERSION="0.11"
NVIM_ROOT="/opt/nvim"
# GitHub-release binaries; ahead of /usr/bin on PATH, so they win over apt's older copies
RELEASE_BIN_DIR="/usr/local/bin"
# HTTPS only, also after a redirect, which curl would otherwise follow to plain HTTP. Retries cover
# transient errors (timeouts, 429, 5xx) only; not for `curl | sh`, where a retry could append a
# second copy to what the shell already read
CURL_OPTS=(--proto '=https' --retry 3 --connect-timeout 10)

####### Output, arguments and shared helpers #######

# Whether to print colors: on a terminal, but not when piped (CI logs) or when NO_COLOR is set
COLOR=0
if [[ -t 1 && "${TERM:-dumb}" != dumb && -z "${NO_COLOR:-}" ]]; then
    COLOR=1
fi

# Print $2 in color $1
function paint() {
    if ((COLOR == 1)); then
        printf '\033[%sm%s\033[0m' "$1" "$2"
    else
        printf '%s' "$2"
    fi
}

function heading() {
    paint "1;36" "$1"
    echo
}

# $1 seconds as 1m5s
function duration() {
    echo "$(($1 / 60))m$(($1 % 60))s"
}

# Print how each "function|Title" argument ended. STEP_SECONDS has one entry per step that ran,
# the last of them the failed one while CURRENT_STEP is set
function print_summary() {
    local step state color took i=0 ran=${#STEP_SECONDS[@]}
    echo
    echo "    Summary:"
    for step in "$@"; do
        state="not run" color=33 took=""
        if ((i < ran)); then
            state="done   " color=32 took="$(duration "${STEP_SECONDS[i]}")"
        fi
        i=$((i + 1))
        if ((i == ran)) && [[ -n "${CURRENT_STEP}" ]]; then
            state="failed " color=31
        fi
        printf '      %2d. ' "${i}"
        paint "${color}" "${state}"
        printf '  %6s  %s\n' "${took}" "${step#*|}"
    done
}

# Print the arguments after $1 as a list behind $1, wrapped to 80 columns
function print_list() {
    local prefix="$1" item line=""
    shift
    for item in "$@"; do
        if [[ -n "${line}" ]] && ((${#prefix} + ${#line} + ${#item} > 77)); then
            echo "${prefix}${line},"
            prefix="${prefix//?/ }"
            line=""
        fi
        line+="${line:+, }${item}"
    done
    echo "${prefix}${line}"
}

function print_plan() {
    local step i=0
    echo "    Steps:"
    for step in "$@"; do
        i=$((i + 1))
        echo "      ${i}. ${step#*|}"
    done
}

# Run each "function|Title" argument under a "==> [i/N] Title" heading and print how long it took,
# then the summary (on_exit prints it when a step fails)
function run_steps() {
    local step i=0 total=$#
    for step in "$@"; do
        i=$((i + 1))
        CURRENT_STEP="[${i}/${total}] ${step#*|}"
        echo
        heading "==> ${CURRENT_STEP}"
        STEP_START="${SECONDS}"
        "${step%%|*}"
        STEP_SECONDS+=("$((SECONDS - STEP_START))")
        echo "    [${i}/${total}] took $(duration "${STEP_SECONDS[i - 1]}")"
    done
    CURRENT_STEP=""
    print_summary "$@"
}

function usage() {
    cat << 'USAGE'
Usage: bash install.sh [--upgrade] [--with GROUPS] [--skip GROUPS] [--cloud]
                       [--list | --dry-run] [--log FILE] [-y]
       bash install.sh [--upgrade] --only GROUPS [...]

Bootstrap packages, Python, dotfiles and Go tools on macOS or Ubuntu.
On a terminal and without options, it asks which groups of packages to install
and remembers the answer for later runs.

Options:
  --upgrade      Also upgrade what is already installed (packages, release
                 tools, Go tools, Nerd Fonts); without it, only what is
                 missing gets installed. Details: docs/configuration.md#updating
  --with GROUPS  Also install these optional groups, e.g. --with cloud; pass it
                 together with --upgrade to upgrade them too
  --cloud        Same as --with cloud: the CLIs aws, az, gcloud and terraform
  --skip GROUPS  Leave these groups out, e.g. --skip ai,fonts
  --only GROUPS  Install only these groups, e.g. --only go or --only git,search
  --list         Show the packages of each group and what they are for, then
                 exit without installing anything
  --dry-run      Also show the steps and what they would do to the dotfiles,
                 then exit without changing anything
  --log FILE     Also add the output to FILE
  -y, --yes      Do not ask which groups to install (nor does any other option)
  -h, --help     Show this help and exit

--list shows the names of the groups in brackets.
USAGE
}

# Report bad arguments with error $1
function usage_error() {
    echo "Error: $1" >&2
    usage >&2
    exit 2
}

function parse_args() {
    while (($# > 0)); do
        case "$1" in
            --upgrade) UPGRADE=1 ;;
            --cloud) WITH+=" cloud" ;;
            --list) LIST=1 ;;
            --dry-run) DRY_RUN=1 ;;
            --log)
                if [[ -z "${2:-}" || "$2" == -* ]]; then
                    usage_error "--log takes a file"
                fi
                LOG_FILE="$2"
                shift
                ;;
            # menu_wanted wants no arguments at all
            -y | --yes) ;;
            --only | --skip | --with)
                if [[ "${2:-}" != [[:alnum:]]* ]]; then
                    usage_error "$1 takes a comma-separated list of groups"
                fi
                case "$1" in
                    --only) ONLY+=" ${2//,/ }" ;;
                    --skip) SKIP+=" ${2//,/ }" ;;
                    --with) WITH+=" ${2//,/ }" ;;
                esac
                shift
                ;;
            -h | --help)
                usage
                exit 0
                ;;
            *) usage_error "Unknown argument: $1" ;;
        esac
        shift
    done
    if [[ -n "${ONLY}" && -n "${WITH}" ]]; then
        usage_error "--only cannot be combined with --with or --cloud; add the group to its list instead"
    fi
    if [[ -n "${ONLY}" && -n "${SKIP}" ]]; then
        usage_error "--only and --skip cannot be combined"
    fi
}

# Succeeds (and says so) when installed tool $1 should be kept, i.e. without --upgrade
function keep_installed() {
    if ((UPGRADE == 1)); then
        return 1
    fi
    echo "$1 found, skip install (--upgrade to update)"
}

# Succeeds (and says so) when tool $1 at version $2 meets the minimum $3 and should be kept
function keep_min_version() {
    version_at_least "$3" "$2" && keep_installed "$1 $2"
}

# Succeeds when version $2 >= $1
function version_at_least() {
    [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | head -n1)" = "$1" ]
}

function detect_os() {
    local os_type
    os_type="$(uname -s)"

    case "${os_type}" in
        Darwin)
            DETECTED_OS="Darwin"
            OS_LABEL="macOS"
            ;;
        Linux)
            if [ ! -f "${OS_RELEASE}" ]; then
                echo "Error: Cannot determine Linux distribution" >&2
                exit 1
            fi
            # shellcheck source=/dev/null
            . "${OS_RELEASE}"
            if [ "${ID:-}" != "ubuntu" ]; then
                echo "Error: Unsupported Linux distribution: ${ID:-unknown}" >&2
                exit 1
            fi
            if ! version_at_least "${UBUNTU_MIN_VERSION}" "${VERSION_ID:-0}"; then
                echo "Error: Unsupported Ubuntu ${VERSION_ID:-}: ${UBUNTU_MIN_VERSION} or newer is required" >&2
                exit 1
            fi
            DETECTED_OS="Linux"
            OS_LABEL="Ubuntu ${VERSION_ID:-}"
            ;;
        *)
            echo "Error: Unsupported OS: ${os_type}" >&2
            exit 1
            ;;
    esac
}

####### Groups and packages #######

# Put what earlier runs installed on PATH, which the caller's shell may lack
function load_env() {
    case "${DETECTED_OS}" in
        Darwin) load_brew_env ;;
        Linux) export PATH="${GO_ROOT}/bin:${HOME}/.local/bin:${PATH}" ;;
    esac
}

# Read packages/catalog.txt into the GROUP_ and ITEM_ arrays
function read_catalog() {
    local name desc sources source here id="" title when
    while IFS='|' read -r name desc sources; do
        # read trims the padding around a column
        read -r name <<< "${name}"
        read -r desc <<< "${desc}"
        case "${name}" in
            "" | "#"*) continue ;;
            "["*)
                # [group] Title | optional
                name="${name#[}"
                id="${name%%]*}" title="${name#*] }" when="${desc}"
                continue
                ;;
        esac
        here=""
        for source in ${sources}; do
            case "${DETECTED_OS}:${source}" in
                Darwin:brew:* | Darwin:cask:* | Linux:apt:* | Linux:direct:*) here+=" ${source}" ;;
                *:go:* | *:repo:* | *:dotfiles:*) here+=" ${source}" ;;
                # install.py installs no fonts on WSL, whose terminals use those of Windows
                Linux:font:*) if ! uname -r | grep -qi microsoft; then here+=" ${source}"; fi ;;
            esac
        done
        if [[ -n "${here}" ]]; then
            if [[ -n "${id}" ]]; then
                # The group's first item for this OS
                GROUP_IDS+=("${id}")
                GROUP_TITLES+=("${title}")
                GROUP_WHEN+=("${when}")
                id=""
            fi
            ITEM_GROUPS+=("$((${#GROUP_IDS[@]} - 1))")
            ITEM_NAMES+=("${name}")
            ITEM_DESCS+=("${desc}")
            ITEM_SOURCES+=("${here# }")
        fi
    done < packages/catalog.txt
}

# Print "source version" for each installed package in the catalog, "-" standing for no version
function installed_sources() {
    local source path gobin sources="${ITEM_SOURCES[*]}" debs=()
    if [[ "${HOME}/.assets" -ef assets ]]; then
        echo "dotfiles:all -"
    fi
    for source in ${sources}; do
        path="${source#*:}"
        case "${source}" in
            apt:*) debs+=("${path}") ;;
            repo:*) if [[ -d "${HOME}/${path}/.git" ]]; then echo "${source} -"; fi ;;
            cask:*)
                # brew lists the others below
                if path="$(app_by_hand "${source}")"; then
                    echo "${source} $(defaults read "${path}/Contents/Info" CFBundleShortVersionString || echo -)"
                fi
                ;;
            font:*)
                path="${HOME}/.local/share/fonts/NerdFonts/${path}"
                if [[ -d "${path}" ]]; then echo "${source} $(sed 's/^v//' "${path}/.release" || echo -)"; fi
                ;;
            direct:go) if command -v go > /dev/null; then echo "${source} $(go env GOVERSION | sed 's/^go//')"; fi ;;
            direct:*)
                case "${path}" in
                    fzf | nvim | uv) path="$(command -v "${path}" || true)" ;;
                    # An older apt copy of the others does not count
                    *) path="${RELEASE_BIN_DIR}/${path}" ;;
                esac
                if [[ -x "${path}" ]]; then echo "${source} $(version_of "${path}" || echo -)"; fi
                ;;
        esac
    done
    # The Go tools: a line "path <package>", then "mod <module> v1.2.3 <checksum>" for each binary
    gobin="$(go env GOBIN)"
    if [[ -z "${gobin}" ]]; then
        gobin="$(go env GOPATH)"
        gobin="${gobin%%:*}/bin"
    fi
    go version -m "${gobin}" |
        awk '$1 == "path" {path = $2} $1 == "mod" {print "go:" path, substr($3, 2)}'
    case "${DETECTED_OS}" in
        Darwin)
            # The newest version comes last; 1.3_3 is a revision of 1.3, and a cask may add ,<build>
            brew list --formula --versions | awk '{sub(/_[0-9]+$/, "", $NF); print "brew:" $1, $NF}'
            brew list --cask --versions | awk '{sub(/,.*/, "", $NF); print "cask:" $1, $NF}'
            ;;
        Linux)
            # 1:2.43.0-1ubuntu7 is version 2.43.0
            # shellcheck disable=SC2016 # these are fields for dpkg-query
            dpkg-query -W -f '${db:Status-Status} apt:${Package} ${Version}\n' "${debs[@]}" |
                sed -nE 's/^installed (apt:[^ ]+) ([0-9]+:)?([^-+~]*).*/\1 \3/p'
            ;;
    esac
}

# The versions are only shown, so a lookup that fails never stops the run: its items count as missing
function read_versions() {
    local installed i source key rest nl=$'\n'
    installed="$(installed_sources 2> /dev/null)" || true
    installed="${nl}${installed}${nl}"
    ITEM_VERSIONS=()
    for ((i = 0; i < ${#ITEM_NAMES[@]}; i++)); do
        ITEM_VERSIONS[i]=""
        # An item's first source tells its version; brew lists hashicorp/tap/terraform as terraform
        source="${ITEM_SOURCES[i]%% *}"
        case "${source}" in brew:*/*) source="brew:${source##*/}" ;; esac
        key="${nl}${source} "
        if [[ "${installed}" == *"${key}"* ]]; then
            rest="${installed#*"${key}"}"
            ITEM_VERSIONS[i]="${rest%%"${nl}"*}"
        fi
    done
}

# Set CHOICE from what the menu saved in an earlier run
function read_choice() {
    local line
    if [[ ! -f "${CHOICE_FILE}" ]]; then
        return
    fi
    while read -r line || [[ -n "${line}" ]]; do
        case "${line}" in
            -core) ;;
            -* | +*) CHOICE+=" ${line}" ;;
        esac
    done < "${CHOICE_FILE}"
}

# Set RUN_GROUPS from the options and CHOICE
function select_groups() {
    local i id given
    read -r -a given <<< "${ONLY}${SKIP}${WITH}"
    for ((i = 0; i < ${#given[@]}; i++)); do
        if [[ " ${GROUP_IDS[*]} " != *" ${given[i]} "* ]]; then
            usage_error "Unknown group: ${given[i]} (there are: ${GROUP_IDS[*]})"
        fi
    done
    if [[ "${SKIP} " == *" core "* ]]; then
        usage_error "The core group cannot be skipped: the installers need it"
    fi

    RUN_GROUPS=" "
    for ((i = 0; i < ${#GROUP_IDS[@]}; i++)); do
        id="${GROUP_IDS[i]}"
        if [[ -n "${ONLY}" ]]; then
            [[ "${ONLY} " == *" ${id} "* ]] || continue
        elif [[ "${SKIP} " == *" ${id} "* ]]; then
            continue
        elif [[ "${WITH} " == *" ${id} "* ]]; then
            :
        elif [[ "${CHOICE} " == *" -${id} "* ]]; then
            continue
        elif [[ "${GROUP_WHEN[i]}" == optional && "${CHOICE} " != *" +${id} "* ]]; then
            continue
        fi
        RUN_GROUPS+="${id} "
    done
}

# Set RUN_SOURCES from RUN_GROUPS
function select_sources() {
    local i id
    RUN_SOURCES=" "
    for ((i = 0; i < ${#ITEM_NAMES[@]}; i++)); do
        id="${GROUP_IDS[ITEM_GROUPS[i]]}"
        # The other groups need the core one, so --only adds what is missing of it
        if in_run "${id}" || [[ "${id}" == core && -z "${ITEM_VERSIONS[i]}" ]]; then
            RUN_SOURCES+="${ITEM_SOURCES[i]} "
        fi
    done
}

# Succeeds when group $1 is in this run
function in_run() {
    [[ "${RUN_GROUPS}" == *" $1 "* ]]
}

# Succeeds when the package with source $1, e.g. brew:fd, is in this run
function wanted() {
    [[ "${RUN_SOURCES}" == *" $1 "* ]]
}

# Print those of the names after $1 whose source of kind $1 is in this run, as "a, b"
function wanted_names() {
    local kind="$1" name names=""
    shift
    for name in "$@"; do
        if wanted "${kind}:${name}"; then names+="${names:+, }${name}"; fi
    done
    echo "${names}"
}

# Print the packages of this run by group, each with its installed version and what it is for
function show_packages() {
    local i id version group="" left_out=""
    echo "    Packages (+ is not installed yet):"
    for ((i = 0; i < ${#ITEM_NAMES[@]}; i++)); do
        wanted "${ITEM_SOURCES[i]%% *}" || continue
        if [[ "${ITEM_GROUPS[i]}" != "${group}" ]]; then
            group="${ITEM_GROUPS[i]}"
            echo "      ${GROUP_TITLES[group]} [${GROUP_IDS[group]}]"
        fi
        version="${ITEM_VERSIONS[i]}"
        if [[ -n "${version}" ]]; then printf '       '; else paint 32 "      +"; fi
        version="${version#-}"
        printf ' %-24s  %s\n' "${ITEM_NAMES[i]}${version:+ ${version}}" "${ITEM_DESCS[i]}"
    done
    for id in "${GROUP_IDS[@]}"; do
        in_run "${id}" || left_out+=" ${id}"
    done
    if [[ -z "${ONLY}" && -n "${left_out}" ]]; then
        echo "    Not in this run:${left_out}"
    fi
}

# Say which apps of this run it skips, because they were installed by hand
function print_skipped_apps() {
    local i app version lines=""
    for ((i = 0; i < ${#ITEM_NAMES[@]}; i++)); do
        # || true: bash 3.2 (macOS) runs the ERR trap for a failing $(...) even inside an if
        if wanted "${ITEM_SOURCES[i]}" && app="$(app_by_hand "${ITEM_SOURCES[i]}" || true)" &&
            [[ -n "${app}" ]]; then
            version="${ITEM_VERSIONS[i]#-}"
            lines+="$(printf '      %-24s  %s' "${ITEM_NAMES[i]}${version:+ ${version}}" "${app}")"$'\n'
        fi
    done
    if [[ -n "${lines}" ]]; then
        echo
        echo "    Skipped, because these apps were installed by hand, not by Homebrew:"
        printf '%s' "${lines}"
        echo "    install.sh does not change or upgrade them; update them in the app itself."
    fi
}

# Succeeds when main, called with $1 arguments, should ask which groups to install
function menu_wanted() {
    [[ "$1" == 0 && -t 0 && -t 1 && -z "${CI:-}" ]]
}

# Print whether each group is in the run, and its packages. The groups are numbered from 0, which is
# core and stays blank, because it cannot be switched off
function print_menu() {
    local i n mark missing names
    for ((n = 0; n < ${#GROUP_IDS[@]}; n++)); do
        mark=" "
        if in_run "${GROUP_IDS[n]}"; then mark="x"; fi
        names=()
        for ((i = 0; i < ${#ITEM_NAMES[@]}; i++)); do
            if ((ITEM_GROUPS[i] == n)); then
                missing="+"
                if [[ -n "${ITEM_VERSIONS[i]}" ]]; then missing=""; fi
                names+=("${missing}${ITEM_NAMES[i]}")
            fi
        done
        print_list "$(printf '     %2s [%s] %-6s  ' "${n#0}" "${mark}" "${GROUP_IDS[n]}")" "${names[@]}"
    done
}

# Let the user change RUN_GROUPS, and save it for later runs
function choose_groups() {
    local i id menu newlines lines=0 note="" reply words
    while true; do
        menu=$'\n'"    Groups to install (+ is not installed yet, core is always included):"$'\n\n'
        menu+="$(print_menu)"$'\n\n'"${note}"
        menu+="    Type numbers to switch groups, l to list the packages or q to quit."
        if ((COLOR == 1 && lines > 0)); then
            # Go up and clear, to draw over the last menu
            printf '\033[%dA\033[J' "${lines}"
        fi
        # The menu and the line of the prompt
        newlines="${menu//[!$'\n']/}"
        lines=$((${#newlines} + 2))
        menu="${menu//\[x\]/$(paint 32 "[x]")}"
        echo "${menu// +/ $(paint 32 +)}"
        if ! read -r -p "    Press Enter to install: " reply; then
            echo
            reply=q
        fi

        note=""
        read -r -a words <<< "${reply//,/ }"
        if ((${#words[@]} == 0)); then
            break
        fi
        for ((i = 0; i < ${#words[@]}; i++)); do
            id="${words[i]}"
            case "${id}" in
                q)
                    echo "    Nothing was installed."
                    exit 0
                    ;;
                l)
                    RUN_SOURCES=" ${ITEM_SOURCES[*]} "
                    echo
                    show_packages
                    # The next menu goes below the list
                    lines=0
                    continue
                    ;;
                [0-9] | [0-9][0-9]) id="${GROUP_IDS[10#${id}]:-${id}}" ;;
            esac
            if [[ "${id}" == core ]]; then
                note+="    The installers need core."$'\n'
            elif [[ " ${GROUP_IDS[*]} " != *" ${id} "* ]]; then
                note+="    There is no group ${id}."$'\n'
            elif in_run "${id}"; then
                RUN_GROUPS="${RUN_GROUPS/ ${id} / }"
            else
                RUN_GROUPS+="${id} "
            fi
        done
    done
    save_choice
}

# Keep how RUN_GROUPS differs from the default groups for later runs
function save_choice() {
    local i id choice=""
    for ((i = 0; i < ${#GROUP_IDS[@]}; i++)); do
        id="${GROUP_IDS[i]}"
        if [[ "${GROUP_WHEN[i]}" == optional ]]; then
            if in_run "${id}"; then choice+="+${id}"$'\n'; fi
        elif ! in_run "${id}"; then
            choice+="-${id}"$'\n'
        fi
    done
    if [[ -z "${choice}" ]]; then
        rm -f "${CHOICE_FILE}"
        return
    fi
    mkdir -p "${CHOICE_FILE%/*}"
    printf '%s' "${choice}" > "${CHOICE_FILE}"
    echo "    Saved in ~${CHOICE_FILE#"${HOME}"}; later runs use the same groups."
}

# Print what this run installed and upgraded; $@ is ITEM_VERSIONS from before it
function print_changes() {
    local before i=0 now installed=() upgraded=()
    read_versions
    for before in "$@"; do
        now="${ITEM_VERSIONS[i]}"
        if [[ -n "${now}" && -z "${before}" ]]; then
            now="${now#-}"
            installed+=("${ITEM_NAMES[i]}${now:+ ${now}}")
        elif [[ -n "${now}" && "${now}" != "${before}" ]]; then
            upgraded+=("${ITEM_NAMES[i]} ${before} -> ${now}")
        fi
        i=$((i + 1))
    done
    echo
    if ((${#installed[@]} + ${#upgraded[@]} == 0)); then
        echo "    No package was installed or upgraded."
    fi
    if ((${#installed[@]} > 0)); then
        echo "    Installed (${#installed[@]}):"
        print_list "      " "${installed[@]}"
    fi
    if ((${#upgraded[@]} > 0)); then
        echo "    Upgraded (${#upgraded[@]}):"
        print_list "      " "${upgraded[@]}"
    fi
}

####### GitHub releases (Ubuntu) #######

# GET api.github.com/$1; GITHUB_TOKEN/GH_TOKEN lifts the 60 requests/hour anonymous limit.
# The header goes through stdin so the token never shows up in ps.
function github_api() {
    local token="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
    if [[ -n "${token}" ]]; then
        curl "${CURL_OPTS[@]}" -fsSL -H @- "https://api.github.com/$1" <<< "Authorization: Bearer ${token}"
    else
        curl "${CURL_OPTS[@]}" -fsSL "https://api.github.com/$1"
    fi
}

# Latest release JSON of GitHub repo $1, asked for once per run: with --upgrade, an outdated
# tool's release_is_latest and its download read the same release. A file, since $(...) is a
# subshell whose variables never reach the next call.
function github_latest_release() {
    local cache="${WORK_DIR}/releases/${1//\//_}.json"
    if [ ! -f "${cache}" ]; then
        mkdir -p "${cache%/*}"
        github_api "repos/$1/releases/latest" > "${cache}.part" || return 1
        mv "${cache}.part" "${cache}"
    fi
    cat "${cache}"
}

# Download the latest release asset of GitHub repo $1 whose name matches regex $2 to file $3,
# verified against the sha256 digest GitHub publishes; sets RELEASE_TAG.
# Call it directly, not in $(...), so RELEASE_TAG reaches the caller.
function github_release_asset() {
    local repo="$1" pattern="$2" out="$3" release asset digest
    release="$(github_latest_release "${repo}")" || return 1
    asset="$(jq -c --arg p "${pattern}" '[.assets[] | select(.name | test($p))] | first // empty' <<< "${release}")"
    if [ -z "${asset}" ]; then
        echo "Error: No ${repo} release asset matches ${pattern}" >&2
        return 1
    fi

    digest="$(jq -r '.digest // empty' <<< "${asset}")"
    if [[ "${digest}" != sha256:* ]]; then
        echo "Error: No sha256 digest for $(jq -r '.name' <<< "${asset}")" >&2
        return 1
    fi

    curl "${CURL_OPTS[@]}" -fsSL -o "${out}" "$(jq -r '.browser_download_url' <<< "${asset}")" || return 1
    echo "${digest#sha256:}  ${out}" | sha256sum -c --quiet - || return 1
    RELEASE_TAG="$(jq -r '.tag_name' <<< "${release}")"
}

function github_latest_tag() {
    github_latest_release "$1" | jq -r '.tag_name'
}

# The first x.y.z that $1 --version prints
function version_of() {
    local output
    output="$("$1" --version 2> /dev/null)" || return 1
    [[ "${output}" =~ [0-9]+\.[0-9]+\.[0-9]+ ]] || return 1
    echo "${BASH_REMATCH[0]}"
}

# Succeeds (and says so) when release binary $2 already is the latest release of GitHub repo $1,
# so --upgrade need not download it again
function release_is_latest() {
    local repo="$1" binary="$2" tag version
    [[ -x "${binary}" ]] || return 1
    tag="$(github_latest_tag "${repo}")" || return 1
    version="$(version_of "${binary}")" || return 1
    [[ "${version}" == "${tag#v}" ]] || return 1
    echo "${binary##*/} ${version} is the latest release, skip"
}

# Succeeds (and says so) when release binary $2 of GitHub repo $1 is installed and should stay:
# always without --upgrade, and with it while it is the latest release
function keep_release() {
    [[ -x "$2" ]] && { keep_installed "${2##*/}" || release_is_latest "$1" "$2"; }
}

# Install executable $3 from the tar.gz release asset of GitHub repo $1 matching regex $2; $4 is its
# name in the archive when that differs
function install_github_binary() {
    local repo="$1" pattern="$2" binary="$3" file="${4:-$3}" tmp_dir
    tmp_dir="$(mktemp -d "${WORK_DIR}/XXXXXX")"
    github_release_asset "${repo}" "${pattern}" "${tmp_dir}/asset.tar.gz"
    echo "Installing ${binary} ${RELEASE_TAG} to ${RELEASE_BIN_DIR}..."
    tar -C "${tmp_dir}" -xzf "${tmp_dir}/asset.tar.gz"
    sudo install -m 0755 "$(find "${tmp_dir}" -type f -name "${file}" | head -n1)" "${RELEASE_BIN_DIR}/${binary}"
}

# Install release binary $1 as install_github_binary does, from repo $2, unless this run leaves it out
# or keeps the installed one
function install_release_tool() {
    if wanted "direct:$1" && ! keep_release "$2" "${RELEASE_BIN_DIR}/$1"; then
        install_github_binary "$2" "$3" "$1" "${4:-}"
    fi
}

####### Ubuntu #######

# $1: arch naming used by the release assets: go (amd64), rust (x86_64/aarch64), nvim (x86_64/arm64),
# node (x64)
function ubuntu_arch() {
    case "$1:$(uname -m)" in
        go:x86_64) echo "amd64" ;;
        node:x86_64) echo "x64" ;;
        go:aarch64 | go:arm64 | nvim:aarch64 | nvim:arm64 | node:aarch64 | node:arm64) echo "arm64" ;;
        rust:x86_64 | nvim:x86_64) echo "x86_64" ;;
        rust:aarch64 | rust:arm64) echo "aarch64" ;;
        *)
            echo "Error: Unsupported architecture for $1: $(uname -m)" >&2
            exit 1
            ;;
    esac
}

# Write /etc/apt/sources.list.d/$1.list for repo "$4" (URL, suite, components), signed by the
# key at URL $3, kept as $2 in APT_KEYRING_DIR (.asc for armored keys, which apt reads as they are)
function add_apt_repo() {
    local name="$1" keyring="${APT_KEYRING_DIR}/$2" key_url="$3" repo="$4" tmp
    # --upgrade: vendors replace their keys now and then
    if [[ ! -f "${keyring}" ]] || ((UPGRADE == 1)); then
        sudo mkdir -p -m 755 "${APT_KEYRING_DIR}"
        # download fully first; a failed curl must not leave a partial keyring behind
        tmp="$(mktemp "${WORK_DIR}/XXXXXX")"
        curl "${CURL_OPTS[@]}" -fsSL -o "${tmp}" "${key_url}"
        sudo install -m 0644 "${tmp}" "${keyring}"
    fi
    echo "deb [arch=$(dpkg --print-architecture) signed-by=${keyring}] ${repo}" |
        sudo tee "/etc/apt/sources.list.d/${name}.list" > /dev/null
}

function add_gh_apt_repo() {
    # Ubuntu's own gh lags far behind; the official repo keeps it current through apt
    add_apt_repo github-cli githubcli-archive-keyring.gpg \
        https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        "https://cli.github.com/packages stable main"
}

function add_claude_apt_repo() {
    # The latest channel, like the claude-code@latest cask on macOS
    add_apt_repo claude-code claude-code.asc https://downloads.claude.ai/keys/claude-code.asc \
        "https://downloads.claude.ai/claude-code/apt/latest latest main"
}

# Suite to use from the apt repo at URL $1: this Ubuntu's codename, or APT_SUITE_FALLBACK while
# the vendor has not published that codename yet (new releases lag behind)
function apt_suite() {
    if curl "${CURL_OPTS[@]}" -fsSIL -o /dev/null "$1/dists/${VERSION_CODENAME}/Release"; then
        echo "${VERSION_CODENAME}"
    else
        echo "No ${VERSION_CODENAME} suite at $1 yet, using ${APT_SUITE_FALLBACK}" >&2
        echo "${APT_SUITE_FALLBACK}"
    fi
}

# Print the packages in file $1 (# comments allowed) that are in this run
function wanted_debs() {
    local name
    sed -e 's/#.*//' "$1" | while read -r name; do
        if [[ -n "${name}" ]] && wanted "apt:${name}"; then echo "${name}"; fi
    done
}

# apt-get install the packages in file $1 that are in this run
function apt_install() {
    local -a pkgs flags=(-y)
    read -r -d '' -a pkgs < <(wanted_debs "$1") || true
    if ((${#pkgs[@]} == 0)); then
        return
    fi
    # Without --upgrade only install what is missing, like winget import --no-upgrade
    if ((UPGRADE == 0)); then
        flags+=(--no-upgrade)
    fi
    # sudo drops exported variables, so pass DEBIAN_FRONTEND through env
    sudo env DEBIAN_FRONTEND=noninteractive apt-get install "${flags[@]}" "${pkgs[@]}"
}

# One apt-get update for all the repos of this run
function refresh_apt() {
    if wanted apt:gh; then
        add_gh_apt_repo
    fi
    if wanted apt:claude-code; then
        add_claude_apt_repo
    fi
    if in_run cloud; then
        add_cloud_apt_repos
    fi
    sudo apt-get update -y
}

function install_pkgs_for_ubuntu() {
    apt_install packages/apt-packages.txt
    if wanted direct:uv; then
        install_uv_for_ubuntu
    fi
}

function install_uv_for_ubuntu() {
    # Written by the uv installer; pipx and pip put uv in ~/.local/bin too, but cannot self update
    local receipt="${XDG_CONFIG_HOME:-${HOME}/.config}/uv/uv-receipt.json"
    # Never let the uv installer edit rc files (they may be symlinks into this repo);
    # common.sh already puts ~/.local/bin on PATH
    if ! command -v uv &> /dev/null; then
        echo "Installing uv to ${HOME}/.local/bin..."
        curl --proto '=https' -LsSf https://astral.sh/uv/install.sh |
            env UV_NO_MODIFY_PATH=1 UV_INSTALL_DIR="${HOME}/.local/bin" sh
    elif ((UPGRADE == 1)) && [[ "$(command -v uv)" == "${HOME}/.local/bin/uv" && -f "${receipt}" ]]; then
        # uv reads a GitHub token (rate limit) only from UV_GITHUB_TOKEN
        local token="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
        echo "Updating uv..."
        if [[ -n "${token}" ]]; then
            UV_GITHUB_TOKEN="${token}" uv self update
        else
            uv self update
        fi
    else
        echo "uv found, skip install"
    fi
}

function link_debian_renamed_tools() {
    # Debian renames fd and bat to avoid clashes; expose the upstream names
    local pair src dst
    for pair in fdfind:fd batcat:bat; do
        src="${pair%%:*}"
        dst="${pair##*:}"
        if command -v "${dst}" &> /dev/null; then
            echo "${dst} found, skip link"
        elif command -v "${src}" &> /dev/null; then
            echo "Linking /usr/local/bin/${dst} to ${src}..."
            sudo ln -sf "$(command -v "${src}")" "/usr/local/bin/${dst}"
        else
            echo "${src} not found, skip link"
        fi
    done
}

# Replace directory $2 with the one that tar.gz $1 holds. Unpacked next to it and renamed at the end,
# so an interrupted run leaves nothing that looks installed. Root would keep the archive's owner, which
# may be the uid of another user here
function unpack_root() {
    sudo rm -rf "$2.new"
    sudo mkdir -p -m 755 "$2.new"
    sudo tar -C "$2.new" --strip-components=1 --no-same-owner -xzf "$1"
    sudo rm -rf "$2"
    sudo mv "$2.new" "$2"
}

function go_is_recent_enough() {
    local current
    command -v go &> /dev/null || return 1
    current="$(go env GOVERSION)"
    version_at_least "${GO_MIN_VERSION}" "${current#go}"
}

function install_go_for_ubuntu() {
    # Bootstrap go only; later versions are fetched by the go command via GOTOOLCHAIN. So a plain
    # --upgrade keeps this one too, and only --upgrade --only go replaces it with the latest.
    if [[ -z "${ONLY}" || "${UPGRADE}" == 0 ]] && go_is_recent_enough; then
        echo "Go $(go env GOVERSION) found, skip bootstrap"
        return
    fi

    local arch version tarball sha256 tmp_dir
    # The first line; with pipefail, `| head -n1` can fail when it closes the pipe early
    version="$(curl "${CURL_OPTS[@]}" -fsSL 'https://go.dev/VERSION?m=text')"
    version="${version%%$'\n'*}"
    # local: the version of this go itself, not of a toolchain it would switch to
    if [[ "$(GOTOOLCHAIN=local go env GOVERSION 2> /dev/null || true)" == "${version}" ]]; then
        echo "${version} is the latest release, skip"
        return
    fi
    arch="$(ubuntu_arch go)"
    tarball="${version}.linux-${arch}.tar.gz"
    sha256="$(curl "${CURL_OPTS[@]}" -fsSL 'https://go.dev/dl/?mode=json' |
        jq -r --arg f "${tarball}" '.[].files[] | select(.filename == $f) | .sha256')"
    if [ -z "${sha256}" ]; then
        echo "Error: Cannot find checksum for ${tarball}" >&2
        exit 1
    fi

    echo "Installing ${version} to ${GO_ROOT}..."
    tmp_dir="$(mktemp -d "${WORK_DIR}/XXXXXX")"
    curl "${CURL_OPTS[@]}" -fsSL -o "${tmp_dir}/${tarball}" "https://go.dev/dl/${tarball}"
    echo "${sha256}  ${tmp_dir}/${tarball}" | sha256sum -c -
    unpack_root "${tmp_dir}/${tarball}" "${GO_ROOT}"
}

function install_release_tools_for_ubuntu() {
    local arch rust_arch current
    arch="$(ubuntu_arch go)"
    rust_arch="$(ubuntu_arch rust)"

    # fzf.vim in the vimrc needs 0.63; 24.04's apt fzf (0.44) even lacks `fzf --bash` / `fzf --zsh`
    current="$(command -v fzf &> /dev/null && fzf --version | cut -d' ' -f1 || echo 0)"
    if wanted direct:fzf && ! keep_min_version fzf "${current}" "${FZF_MIN_VERSION}" &&
        ! release_is_latest junegunn/fzf "${RELEASE_BIN_DIR}/fzf"; then
        install_github_binary junegunn/fzf "^fzf-.*-linux_${arch}\\.tar\\.gz$" fzf
    fi

    # 24.04's apt eza (0.18) and delta (0.16) are far behind upstream; the GitHub releases
    # keep every supported Ubuntu on the same version, so only our own copy counts as installed
    install_release_tool eza eza-community/eza "^eza_${rust_arch}-unknown-linux-gnu\\.tar\\.gz$"
    install_release_tool delta dandavison/delta "^delta-.*-${rust_arch}-unknown-linux-gnu\\.tar\\.gz$"
    # starship publishes aarch64 builds for musl only; the static binary runs on any Ubuntu
    install_release_tool starship starship/starship "^starship-${rust_arch}-unknown-linux-musl\\.tar\\.gz$"
    # apt's yq is a different tool, 24.04's apt has no lazygit, and neither release has actionlint
    install_release_tool yq mikefarah/yq "^yq_linux_${arch}\\.tar\\.gz$" "yq_linux_${arch}"
    install_release_tool lazygit jesseduffield/lazygit "^lazygit_.*_linux_$(ubuntu_arch nvim)\\.tar\\.gz$"
    install_release_tool actionlint rhysd/actionlint "^actionlint_.*_linux_${arch}\\.tar\\.gz$"
    install_release_tool copilot github/copilot-cli "^copilot-linux-$(ubuntu_arch node)\\.tar\\.gz$"
}

function install_neovim_for_ubuntu() {
    # 24.04's apt has 0.9 (26.04: 0.11); the vimrc's native LSP setup needs 0.11
    local current tmp_dir arch
    current="$(version_of nvim || echo 0)"
    if keep_min_version Neovim "${current}" "${NVIM_MIN_VERSION}"; then
        return
    fi

    if ! release_is_latest neovim/neovim "${NVIM_ROOT}/bin/nvim"; then
        arch="$(ubuntu_arch nvim)"
        tmp_dir="$(mktemp -d "${WORK_DIR}/XXXXXX")"
        github_release_asset neovim/neovim "^nvim-linux-${arch}\\.tar\\.gz$" "${tmp_dir}/nvim.tar.gz"
        echo "Installing Neovim ${RELEASE_TAG} to ${NVIM_ROOT}..."
        unpack_root "${tmp_dir}/nvim.tar.gz" "${NVIM_ROOT}"
    fi
    # Also for the latest release: an earlier run may have been interrupted right before this
    if [[ ! "${RELEASE_BIN_DIR}/nvim" -ef "${NVIM_ROOT}/bin/nvim" ]]; then
        sudo ln -sf "${NVIM_ROOT}/bin/nvim" "${RELEASE_BIN_DIR}/nvim"
    fi
}

function add_cloud_apt_repos() {
    echo "Adding the Azure CLI, Google Cloud CLI and HashiCorp apt repos..."
    local azure="https://packages.microsoft.com/repos/azure-cli"
    local hashicorp="https://apt.releases.hashicorp.com"
    local azure_suite hashicorp_suite
    azure_suite="$(apt_suite "${azure}")"
    hashicorp_suite="$(apt_suite "${hashicorp}")"
    add_apt_repo azure-cli microsoft.asc https://packages.microsoft.com/keys/microsoft.asc \
        "${azure} ${azure_suite} main"
    add_apt_repo google-cloud-sdk cloud.google.asc https://packages.cloud.google.com/apt/doc/apt-key.gpg \
        "https://packages.cloud.google.com/apt cloud-sdk main"
    add_apt_repo hashicorp hashicorp.asc "${hashicorp}/gpg" "${hashicorp} ${hashicorp_suite} main"
}

function install_cloud_pkgs_for_ubuntu() {
    apt_install packages/apt-cloud-packages.txt
}

# Succeeds when PGP signature $2 of file $3 is from the armored public key $1
function verify_signature() {
    local keyring
    keyring="$(mktemp "${WORK_DIR}/XXXXXX")"
    # gpgv reads only binary keys: decode what is between the armor's empty line and its checksum
    sed -n '/^$/,/^[=-]/{/^[^=-]/p;}' "$1" | base64 -d > "${keyring}"
    gpgv --keyring "${keyring}" "$2" "$3"
}

function install_aws_cli_for_ubuntu() {
    # No apt repo; AWS's installer keeps the CLI in AWS_CLI_ROOT and links it into RELEASE_BIN_DIR.
    # It runs as root, so check its signature first; AWS publishes no checksum.
    if [[ -x "${RELEASE_BIN_DIR}/aws" ]] && keep_installed "AWS CLI"; then
        return
    fi

    local arch tmp_dir zip url
    arch="$(ubuntu_arch rust)"
    tmp_dir="$(mktemp -d "${WORK_DIR}/XXXXXX")"
    echo "Installing the latest AWS CLI v2 to ${AWS_CLI_ROOT}..."
    zip="${tmp_dir}/awscliv2.zip"
    url="https://awscli.amazonaws.com/awscli-exe-linux-${arch}.zip"
    curl "${CURL_OPTS[@]}" -fsSL -o "${zip}" "${url}"
    curl "${CURL_OPTS[@]}" -fsSL -o "${zip}.sig" "${url}.sig"
    verify_signature packages/aws-cli.asc "${zip}.sig" "${zip}"
    unzip -q "${zip}" -d "${tmp_dir}"
    # --update replaces an existing install instead of failing on it
    sudo "${tmp_dir}/aws/install" --bin-dir "${RELEASE_BIN_DIR}" --install-dir "${AWS_CLI_ROOT}" --update
}

####### macOS #######

function load_brew_env() {
    local brew_bin
    for brew_bin in /opt/homebrew/bin/brew /usr/local/bin/brew; do
        if [ -x "${brew_bin}" ]; then
            eval "$("${brew_bin}" shellenv)"
            # shellenv prints nothing when PATH already starts with brew's directories
            export HOMEBREW_PREFIX="${HOMEBREW_PREFIX:-${brew_bin%/bin/brew}}"
            return
        fi
    done
}

# Succeeds and prints the path of the app that $1, e.g. cask:iterm2, stands for when it is there but
# not from brew. brew would take it over and, when macOS does not let the terminal change other apps
# (App Management), fail on one whose permissions it wants to fix, like Docker Desktop
function app_by_hand() {
    local app
    case "$1" in
        cask:claude) app="Claude.app" ;;
        cask:docker-desktop) app="Docker.app" ;;
        cask:iterm2) app="iTerm.app" ;;
        *) return 1 ;;
    esac
    if [[ ! -d "${APPS_DIR}/${app}" || -d "${HOMEBREW_PREFIX:-}/Caskroom/${1#*:}" ]]; then
        return 1
    fi
    echo "${APPS_DIR}/${app}"
}

# Print the Brewfile lines of the packages in this run, without the apps installed by hand: with $1
# basics those that install_brew_basics_for_darwin takes, with others the rest
function wanted_brews() {
    local line kind name part
    cat packages/Brewfile packages/Brewfile.cloud packages/Brewfile.optional | while read -r line; do
        kind="${line%% *}"
        name="${line#*\"}"
        name="${name%%\"*}"
        part=others
        case "${kind}:${name}" in
            brew:go | brew:uv | brew:zsh) part=basics ;;
        esac
        case "${kind}" in
            brew | cask) wanted "${kind}:${name}" || continue ;;
            tap) [[ "${RUN_SOURCES}" == *" brew:${name}/"* ]] || continue ;;
            *) continue ;;
        esac
        if app_by_hand "${kind}:${name}" > /dev/null; then continue; fi
        if [[ "${part}" == "$1" ]]; then echo "${line}"; fi
    done
}

# One brew bundle of the Brewfile on stdin. Without --upgrade only install what is missing, like
# winget import --no-upgrade; an explicit --upgrade also wins over HOMEBREW_BUNDLE_NO_UPGRADE
function brew_bundle() {
    if ((UPGRADE == 1)); then
        brew bundle install --upgrade --file=-
    else
        # greedy only matters to upgrades, and brew installs a cask that has it on its own, after
        # the batch whose downloads run concurrently
        sed 's/, greedy: true$//' | brew bundle install --no-upgrade --file=-
    fi
}

# Homebrew itself; with --upgrade also its package lists. Only the first call does anything
function setup_brew() {
    if ((BREW_READY == 1)); then
        return
    fi
    local installer
    # brew may be installed but not on PATH yet (e.g. /opt/homebrew on a fresh shell)
    load_brew_env
    if ! command -v brew &> /dev/null; then
        echo "Homebrew not found, installing..."
        # Not inside the bash call, which would run an empty script when the download fails
        installer="$(curl "${CURL_OPTS[@]}" -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
        /bin/bash -c "${installer}"
        load_brew_env
    fi

    if ((UPGRADE == 1)); then
        brew update
    fi
    BREW_READY=1
}

# Go and uv first, so the Go tools build while the rest installs; upgrading go now also keeps the
# later brew bundle from replacing it during that build. zsh for change_default_shell_to_zsh
function install_brew_basics_for_darwin() {
    setup_brew
    wanted_brews basics | brew_bundle
}

# One brew bundle installs everything else in one batch, so the cloud casks download alongside
function install_pkgs_for_darwin() {
    setup_brew
    # claude-code@latest conflicts with the claude-code cask that an older Brewfile installed
    if wanted cask:claude-code@latest && brew list --cask claude-code &> /dev/null; then
        echo "Replacing the claude-code cask with claude-code@latest..."
        # First, so a failed download does not leave the machine without claude
        brew fetch --cask claude-code@latest
        brew uninstall --cask claude-code
    fi
    wanted_brews others | brew_bundle
}

####### Python, install.py and the background Go tools build #######

function setup_python() {
    # No argument: uv reads the version from .python-version
    uv python install --default
    # Sync once up front, so install.py runs never sync .venv at the same time; runtime
    # deps only, and --inexact keeps the dev group that the first make lint/test/check adds
    uv sync --locked --no-dev --inexact
}

# Build the Go tools (install.py -t) in the background, so the compile runs while later steps install
# packages; wait_go_tools prints its output
function start_go_tools() {
    local args=(-t -y)
    if ((UPGRADE == 1)); then
        args+=(--upgrade)
    fi
    GO_TOOLS_LOG="${WORK_DIR}/go-tools.log"
    uv run --locked --no-dev install.py "${args[@]}" < /dev/null > "${GO_TOOLS_LOG}" 2>&1 &
    GO_TOOLS_PID=$!
    echo "Building the Go tools in the background; their output follows once they are done"
}

# Run install.py with the actions $@
function install_py() {
    local args=("$@" -y)
    if ((UPGRADE == 1)); then
        args+=(--upgrade)
    fi
    uv run --locked --no-dev install.py "${args[@]}"
}

# Before the packages, so a package that fails does not leave the machine without its dotfiles.
# Not install_py: install.py warns that --upgrade does nothing for these
function link_dotfiles() {
    uv run --locked --no-dev install.py -d -g -y
}

function install_fonts() {
    install_py -f
}

function run_go_tools() {
    install_py -t
}

# Print what the install.py steps of this run would do. Not through uv, which would set up .venv
function preview_install_py() {
    local args=()
    if in_run shell; then args+=(-d -g); fi
    if in_run fonts && [[ "${DETECTED_OS}" == Linux ]]; then args+=(-f); fi
    if in_run go; then args+=(-t); fi
    if ((${#args[@]} == 0)); then
        return
    fi
    echo
    if [[ ! -x .venv/bin/python ]]; then
        echo "    Python is not set up yet, so what install.py would do is not shown."
        return
    fi
    if ((UPGRADE == 1)) && [[ "${args[*]}" == *-[ft]* ]]; then
        args+=(--upgrade)
    fi
    .venv/bin/python install.py "${args[@]}" -y --dry-run
}

function wait_go_tools() {
    local status=0
    wait "${GO_TOOLS_PID}" || status=$?
    GO_TOOLS_PID=""
    cat "${GO_TOOLS_LOG}"
    return "${status}"
}

# A failed step or Ctrl-C (which background jobs ignore) ends install.sh before wait_go_tools;
# stop the build with it (go commands already running finish on their own)
function stop_go_tools() {
    if [[ -n "${GO_TOOLS_PID}" ]]; then
        kill "${GO_TOOLS_PID}" 2> /dev/null || true
    fi
}

####### Login shell #######

# The user's login shell from the account database; $SHELL stays stale until the next login
function login_shell() {
    local user
    user="$(id -un)"
    case "$(uname -s)" in
        Darwin) dscl . -read "/Users/${user}" UserShell | sed 's/^UserShell: //' ;;
        *) getent passwd "${user}" | cut -d: -f7 ;;
    esac
}

function change_default_shell_to_zsh() {
    local zsh_path user
    zsh_path="$(command -v zsh)"
    user="$(id -un)"

    if ! grep -qxF "${zsh_path}" /etc/shells; then
        echo "Adding ${zsh_path} to /etc/shells..."
        echo "${zsh_path}" | sudo tee -a /etc/shells > /dev/null
    fi

    if [ "$(login_shell)" == "${zsh_path}" ]; then
        echo "Default shell is already ${zsh_path}, skip chsh"
    elif [[ "$(uname -s)" != Darwin ]] && ! getent -s files passwd "${user}" > /dev/null; then
        # chsh fails for these, as it only edits that file
        echo "${user} is not in /etc/passwd (LDAP, AD, ...), skip chsh;" \
            "have its login shell set to ${zsh_path} where the account is managed"
    else
        echo "Changing default shell to ${zsh_path}..."
        # Unlike plain chsh, sudo asks for no password while it has one cached
        sudo chsh -s "${zsh_path}" "${user}"
    fi
}

####### Plan and main #######

# Add step $2 ("function|Title") when group $1 is in this run
function plan_group() {
    if in_run "$1"; then STEPS+=("$2"); fi
}

# Every step goes in STEPS, so the plan printed up front matches what runs; those that have nothing
# to do for the groups of this run stay out.
# The login shell changes early: it can ask for a password, which should not wait until everything is
# installed (caching it up front does not help, since brew resets sudo's cached credentials).
function plan_steps() {
    local missing="Install missing" latest="Install" names setup
    if ((UPGRADE == 1)); then
        missing="Install and upgrade" latest="Install the latest"
    fi

    STEPS=()
    if [[ "${DETECTED_OS}" == Darwin ]]; then
        names="$(wanted_names brew go uv zsh)"
        if [[ -n "${names}" ]]; then
            STEPS+=("install_brew_basics_for_darwin|${missing} ${names} (Homebrew)")
        fi
        plan_group shell "change_default_shell_to_zsh|Make zsh the default shell"
    else
        if [[ "${RUN_SOURCES}" == *" apt:"* ]]; then
            STEPS+=("refresh_apt|Add the apt repos and refresh the package lists")
        fi
        names="$(wanted_names direct uv)"
        if [[ -n "$(wanted_debs packages/apt-packages.txt)" ]]; then
            names="apt packages${names:+ and uv}"
        fi
        if [[ -n "${names}" ]]; then
            STEPS+=("install_pkgs_for_ubuntu|${missing} ${names}")
        fi
        plan_group shell "change_default_shell_to_zsh|Make zsh the default shell"
        plan_group search "link_debian_renamed_tools|Link fdfind / batcat as fd / bat"
        plan_group go "install_go_for_ubuntu|Bootstrap Go"
    fi
    # The steps that run install.py need it too; on macOS the fonts come from the Brewfile
    if in_run core || in_run shell || in_run go || { in_run fonts && [[ "${DETECTED_OS}" == Linux ]]; }; then
        STEPS+=("setup_python|Set up Python")
    fi

    # The steps from here on run while the Go tools compile
    setup=${#STEPS[@]}
    plan_group shell "link_dotfiles|Run install.py (dotfiles, git repos)"
    if [[ "${DETECTED_OS}" == Darwin ]]; then
        if [[ -n "$(wanted_brews others)" ]]; then
            STEPS+=("install_pkgs_for_darwin|${missing} Homebrew packages")
        fi
    else
        names="$(wanted_names direct fzf eza delta starship yq lazygit actionlint copilot)"
        if [[ -n "${names}" ]]; then
            STEPS+=("install_release_tools_for_ubuntu|${latest} ${names} (GitHub releases)")
        fi
        plan_group editor "install_neovim_for_ubuntu|${latest} Neovim (GitHub release)"
        plan_group cloud "install_cloud_pkgs_for_ubuntu|${missing} az, gcloud, terraform (vendor apt repos)"
        plan_group cloud "install_aws_cli_for_ubuntu|${latest} AWS CLI (official installer)"
        plan_group fonts "install_fonts|Run install.py (fonts)"
    fi
    if ! in_run go; then
        return
    fi
    if ((${#STEPS[@]} == setup)); then
        # Nothing to run meanwhile, so build in the foreground
        STEPS+=("run_go_tools|${missing} Go tools (install.py -t)")
    else
        STEPS=(
            "${STEPS[@]:0:setup}"
            "start_go_tools|Start building the Go tools in the background (install.py -t)"
            "${STEPS[@]:setup}"
            "wait_go_tools|Wait for the Go tools build"
        )
    fi
}

# main's EXIT trap; CURRENT_STEP is still set when a step failed, called exit or was interrupted
function on_exit() {
    stop_go_tools
    rm -rf "${WORK_DIR}"
    if [[ -n "${CURRENT_STEP}" ]]; then
        STEP_SECONDS+=("$((SECONDS - STEP_START))")
        {
            print_summary "${STEPS[@]}"
            echo "    Fix the error above and run the same command again; it skips what is installed."
        } >&2
    fi
}

function main() {
    parse_args "$@"
    if [[ -z "${LOG_FILE}" ]]; then
        run_installer $#
        return
    fi

    if ! echo "$(date '+%Y-%m-%d %H:%M:%S') install.sh $*" >> "${LOG_FILE}"; then
        usage_error "Cannot write to ${LOG_FILE}"
    fi
    COLOR=0
    # Without set -e, so that a failed run does not end this shell before it passes on the exit code;
    # tee -i also logs what a run prints when Ctrl-C ends it
    set +eo pipefail
    {
        set -eo pipefail
        run_installer $#
    } 2>&1 | tee -ia "${LOG_FILE}"
    exit "${PIPESTATUS[0]}"
}

# The whole run, for a command line with $1 arguments
function run_installer() {
    cd "$(dirname "${BASH_SOURCE[0]}")"
    WORK_DIR="$(mktemp -d)"
    trap on_exit EXIT

    detect_os
    load_env
    read_catalog
    read_choice
    select_groups

    local mode="install" hint="" groups="${RUN_GROUPS# }"
    if ((UPGRADE == 1)); then
        mode="upgrade"
    fi
    if [[ -n "${ONLY}" ]]; then
        groups="${groups% }"
        mode+=" only ${groups// /, }"
    fi
    if ((LIST == 1)); then
        heading "==> App-env-installer: what gets installed on ${OS_LABEL}"
    elif ((DRY_RUN == 1)); then
        heading "==> App-env-installer: ${mode} on ${OS_LABEL} (dry run)"
    else
        heading "==> App-env-installer: ${mode} on ${OS_LABEL}"
    fi
    read_versions
    if menu_wanted "$1"; then
        choose_groups
    elif [[ -z "${ONLY}" && -f "${CHOICE_FILE}" ]]; then
        echo "    Using the groups saved in ~${CHOICE_FILE#"${HOME}"}."
        echo "    To change them, run install.sh without options."
    fi
    select_sources
    show_packages
    print_skipped_apps
    if ((LIST == 1)); then
        return
    fi

    plan_steps
    if ((${#STEPS[@]} == 0)); then
        echo
        heading "==> Nothing to install."
        return
    fi
    print_plan "${STEPS[@]}"
    if ((DRY_RUN == 1)); then
        preview_install_py
        echo
        heading "==> Dry run: nothing was changed."
        return
    fi

    local before=("${ITEM_VERSIONS[@]}")
    if in_run shell; then
        hint=" Open a new terminal to load the shell config."
    fi
    run_steps "${STEPS[@]}"
    print_changes "${before[@]}"

    echo
    heading "==> Done in $(duration "${SECONDS}") (${mode}).${hint}"
    if ((UPGRADE == 0)); then
        echo "    Installed tools were kept as they are; 'make upgrade' also updates them."
    fi
}

# Sourcing only defines the functions (tests/test_shell.py)
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
