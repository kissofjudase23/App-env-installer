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
CLOUD=0
# go or cloud: run only that part (--only)
ONLY=""
# Only show the packages (--list)
LIST=0
# packages/catalog.txt without what this OS does not install (read_catalog), one entry per item
ITEM_GROUPS=()
ITEM_NAMES=()
ITEM_DESCS=()
ITEM_SOURCES=()
# Its installed version, "-" when that is unknown, empty when it is missing (read_versions)
ITEM_VERSIONS=()
# "function|Title" steps plan_steps picks for main
STEPS=()
# "[i/N] Title" of the step run_steps is in, for on_error and on_exit
CURRENT_STEP=""
# When that step started, and the seconds each step before it took
STEP_START=0
STEP_SECONDS=()
# The background Go tools build (start_go_tools) and its output
GO_TOOLS_PID=""
GO_TOOLS_LOG=""

# Minimum versions and install locations
UBUNTU_MIN_VERSION="24.04"
# Read by detect_os; tests point it at a fixture
OS_RELEASE="/etc/os-release"
# Suite for vendor apt repos that have not published this Ubuntu's codename yet
APT_SUITE_FALLBACK="noble"
AWS_CLI_ROOT="/usr/local/aws-cli"
GO_MIN_VERSION="1.21"
GO_ROOT="/usr/local/go"
FZF_MIN_VERSION="0.63"
NVIM_MIN_VERSION="0.11"
NVIM_ROOT="/opt/nvim"
# GitHub-release binaries; ahead of /usr/bin on PATH, so they win over apt's older copies
RELEASE_BIN_DIR="/usr/local/bin"
# Transient errors (timeouts, 429, 5xx) only; not for `curl | sh`, where a retry could
# append a second copy to what the shell already read
CURL_RETRY=(--retry 3 --connect-timeout 10)

####### Output, arguments and shared helpers #######

# Print $2 in color $1 on a terminal; plain when piped (CI logs) or NO_COLOR is set
function paint() {
    if [[ -t 1 && -z "${NO_COLOR:-}" ]]; then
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

# Print the arguments as a list, wrapped to 80 columns
function print_list() {
    local item line=""
    for item in "$@"; do
        if [[ -n "${line}" ]] && ((${#line} + ${#item} > 71)); then
            echo "      ${line},"
            line=""
        fi
        line+="${line:+, }${item}"
    done
    echo "      ${line}"
}

# Print the plan, run each "function|Title" argument under a "==> [i/N] Title" heading and print
# how long it took, then the summary (on_exit prints it when a step fails)
function run_steps() {
    local step i=0 total=$#
    echo "    Steps:"
    for step in "$@"; do
        i=$((i + 1))
        echo "      ${i}. ${step#*|}"
    done

    i=0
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
Usage: bash install.sh [--upgrade] [--cloud | --only go|cloud] [--list]

Bootstrap packages, Python, dotfiles and Go tools on macOS or Ubuntu.

Options:
  --upgrade   Also upgrade what is already installed (packages, release
              tools, Go tools, Nerd Fonts); without it, only what is
              missing gets installed. Details: docs/configuration.md#updating
  --cloud     Also install the cloud CLIs aws, az, gcloud and terraform;
              pass it together with --upgrade to upgrade them too
  --only PART Do only this part, on a machine that is already set up:
              go (Go and the Go tools) or cloud (the cloud CLIs)
  --list      Show the packages and what each is for, then exit without
              installing anything; add --cloud to include the cloud CLIs
  -h, --help  Show this help and exit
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
            --cloud) CLOUD=1 ;;
            --list) LIST=1 ;;
            --only)
                case "${2:-}" in
                    go | cloud) ONLY="$2" ;;
                    *) usage_error "--only takes go or cloud" ;;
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
    if [[ -n "${ONLY}" ]] && ((CLOUD == 1)); then
        usage_error "--only and --cloud cannot be combined"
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

####### Packages #######

# Put what earlier runs installed on PATH, which the caller's shell may lack
function load_env() {
    case "${DETECTED_OS}" in
        Darwin) load_brew_env ;;
        Linux) export PATH="${GO_ROOT}/bin:${HOME}/.local/bin:${PATH}" ;;
    esac
}

function read_catalog() {
    local name desc sources source here group=""
    while IFS='|' read -r name desc sources; do
        # read trims the padding around a column
        read -r name <<< "${name}"
        read -r desc <<< "${desc}"
        case "${name}" in
            "" | "#"*) continue ;;
            "["*"]")
                group="${name:1:${#name}-2}"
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
            ITEM_GROUPS+=("${group}")
            ITEM_NAMES+=("${name}")
            ITEM_DESCS+=("${desc}")
            ITEM_SOURCES+=("${here# }")
        fi
    done < packages/catalog.txt
}

# Succeeds when catalog item number $1 is part of this run
function in_this_run() {
    local group="${ITEM_GROUPS[$1]}"
    case "${ONLY}" in
        go) [[ "${group}" == "Go" ]] ;;
        cloud) [[ "${group}" == "Cloud CLIs" ]] ;;
        *) ((CLOUD == 1)) || [[ "${group}" != "Cloud CLIs" ]] ;;
    esac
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
            font:*)
                path="${HOME}/.local/share/fonts/NerdFonts/${path}"
                if [[ -d "${path}" ]]; then echo "${source} $(sed 's/^v//' "${path}/.release" || echo -)"; fi
                ;;
            direct:go) if command -v go > /dev/null; then echo "${source} $(go env GOVERSION | sed 's/^go//')"; fi ;;
            direct:*)
                case "${path}" in
                    fzf | nvim | uv) path="$(command -v "${path}")" ;;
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

# Print the packages of this run by group, each with its installed version and what it is for
function show_packages() {
    local i version group=""
    echo "    Packages (+ is not installed yet):"
    for ((i = 0; i < ${#ITEM_NAMES[@]}; i++)); do
        in_this_run "${i}" || continue
        if [[ "${ITEM_GROUPS[i]}" != "${group}" ]]; then
            group="${ITEM_GROUPS[i]}"
            echo "      ${group}"
        fi
        version="${ITEM_VERSIONS[i]}"
        if [[ -n "${version}" ]]; then printf '       '; else paint 32 "      +"; fi
        version="${version#-}"
        printf ' %-24s  %s\n' "${ITEM_NAMES[i]}${version:+ ${version}}" "${ITEM_DESCS[i]}"
    done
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
        print_list "${installed[@]}"
    fi
    if ((${#upgraded[@]} > 0)); then
        echo "    Upgraded (${#upgraded[@]}):"
        print_list "${upgraded[@]}"
    fi
}

####### GitHub releases (Ubuntu) #######

# GET api.github.com/$1; GITHUB_TOKEN/GH_TOKEN lifts the 60 requests/hour anonymous limit.
# The header goes through stdin so the token never shows up in ps.
function github_api() {
    local token="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
    if [[ -n "${token}" ]]; then
        curl "${CURL_RETRY[@]}" -fsSL -H @- "https://api.github.com/$1" <<< "Authorization: Bearer ${token}"
    else
        curl "${CURL_RETRY[@]}" -fsSL "https://api.github.com/$1"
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

    curl "${CURL_RETRY[@]}" -fsSL -o "${out}" "$(jq -r '.browser_download_url' <<< "${asset}")" || return 1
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

####### Ubuntu #######

# $1: arch naming used by the release assets: go (amd64), rust (x86_64/aarch64), nvim (x86_64/arm64)
function ubuntu_arch() {
    case "$1:$(uname -m)" in
        go:x86_64) echo "amd64" ;;
        go:aarch64 | go:arm64 | nvim:aarch64 | nvim:arm64) echo "arm64" ;;
        rust:x86_64 | nvim:x86_64) echo "x86_64" ;;
        rust:aarch64 | rust:arm64) echo "aarch64" ;;
        *)
            echo "Error: Unsupported architecture for $1: $(uname -m)" >&2
            exit 1
            ;;
    esac
}

# Write /etc/apt/sources.list.d/$1.list for repo "$4" (URL, suite, components), signed by the
# key at URL $3, kept as /etc/apt/keyrings/$2 (.asc for armored keys, which apt reads as they are)
function add_apt_repo() {
    local name="$1" keyring="/etc/apt/keyrings/$2" key_url="$3" repo="$4" tmp
    if [ ! -f "${keyring}" ]; then
        sudo mkdir -p -m 755 /etc/apt/keyrings
        # download fully first; a failed curl must not leave a partial keyring behind
        tmp="$(mktemp "${WORK_DIR}/XXXXXX")"
        curl "${CURL_RETRY[@]}" -fsSL -o "${tmp}" "${key_url}"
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

# Suite to use from the apt repo at URL $1: this Ubuntu's codename, or APT_SUITE_FALLBACK while
# the vendor has not published that codename yet (new releases lag behind)
function apt_suite() {
    if curl "${CURL_RETRY[@]}" -fsSIL -o /dev/null "$1/dists/${VERSION_CODENAME}/Release"; then
        echo "${VERSION_CODENAME}"
    else
        echo "No ${VERSION_CODENAME} suite at $1 yet, using ${APT_SUITE_FALLBACK}" >&2
        echo "${APT_SUITE_FALLBACK}"
    fi
}

# apt-get install the packages listed in file $1 (# comments allowed)
function apt_install() {
    local -a pkgs flags=(-y)
    read -r -d '' -a pkgs < <(sed -e 's/#.*//' "$1") || true
    # Without --upgrade only install what is missing, like winget import --no-upgrade
    if ((UPGRADE == 0)); then
        flags+=(--no-upgrade)
    fi
    # sudo drops exported variables, so pass DEBIAN_FRONTEND through env
    sudo env DEBIAN_FRONTEND=noninteractive apt-get install "${flags[@]}" "${pkgs[@]}"
}

function install_pkgs_for_ubuntu() {
    echo "Installing apt packages for Ubuntu..."

    add_gh_apt_repo
    # One apt-get update for both: install_cloud_pkgs_for_ubuntu installs from these repos later
    if ((CLOUD == 1)); then
        add_cloud_apt_repos
    fi
    sudo apt-get update -y
    apt_install packages/apt-packages.txt

    # Never let the uv installer edit rc files (they may be symlinks into this repo);
    # common.sh already puts ~/.local/bin on PATH
    if ! command -v uv &> /dev/null; then
        echo "Installing uv to ${HOME}/.local/bin..."
        curl -LsSf https://astral.sh/uv/install.sh |
            env UV_NO_MODIFY_PATH=1 UV_INSTALL_DIR="${HOME}/.local/bin" sh
    elif ((UPGRADE == 1)) && [[ "$(command -v uv)" == "${HOME}/.local/bin/uv" ]]; then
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

function go_is_recent_enough() {
    local current
    command -v go &> /dev/null || return 1
    current="$(go env GOVERSION)"
    version_at_least "${GO_MIN_VERSION}" "${current#go}"
}

function install_go_for_ubuntu() {
    # Bootstrap go only; later versions are fetched by the go command via GOTOOLCHAIN. So a plain
    # --upgrade keeps this one too, and only --upgrade --only go replaces it with the latest.
    if [[ "${ONLY}:${UPGRADE}" != go:1 ]] && go_is_recent_enough; then
        echo "Go $(go env GOVERSION) found, skip bootstrap"
        return
    fi

    local arch version tarball sha256 tmp_dir
    version="$(curl "${CURL_RETRY[@]}" -fsSL 'https://go.dev/VERSION?m=text' | head -n1)"
    # local: the version of this go itself, not of a toolchain it would switch to
    if [[ "$(GOTOOLCHAIN=local go env GOVERSION 2> /dev/null || true)" == "${version}" ]]; then
        echo "${version} is the latest release, skip"
        return
    fi
    arch="$(ubuntu_arch go)"
    tarball="${version}.linux-${arch}.tar.gz"
    sha256="$(curl "${CURL_RETRY[@]}" -fsSL 'https://go.dev/dl/?mode=json' |
        jq -r --arg f "${tarball}" '.[].files[] | select(.filename == $f) | .sha256')"
    if [ -z "${sha256}" ]; then
        echo "Error: Cannot find checksum for ${tarball}" >&2
        exit 1
    fi

    echo "Installing ${version} to ${GO_ROOT}..."
    tmp_dir="$(mktemp -d "${WORK_DIR}/XXXXXX")"
    curl "${CURL_RETRY[@]}" -fsSL -o "${tmp_dir}/${tarball}" "https://go.dev/dl/${tarball}"
    echo "${sha256}  ${tmp_dir}/${tarball}" | sha256sum -c -
    sudo rm -rf "${GO_ROOT}"
    sudo tar -C "$(dirname "${GO_ROOT}")" -xzf "${tmp_dir}/${tarball}"
}

function install_release_tools_for_ubuntu() {
    local arch rust_arch current
    arch="$(ubuntu_arch go)"
    rust_arch="$(ubuntu_arch rust)"

    # fzf.vim in the vimrc needs 0.63; 24.04's apt fzf (0.44) even lacks `fzf --bash` / `fzf --zsh`
    current="$(command -v fzf &> /dev/null && fzf --version | cut -d' ' -f1 || echo 0)"
    if ! keep_min_version fzf "${current}" "${FZF_MIN_VERSION}" &&
        ! release_is_latest junegunn/fzf "${RELEASE_BIN_DIR}/fzf"; then
        install_github_binary junegunn/fzf "^fzf-.*-linux_${arch}\\.tar\\.gz$" fzf
    fi

    # 24.04's apt eza (0.18) and delta (0.16) are far behind upstream; the GitHub releases
    # keep every supported Ubuntu on the same version, so only our own copy counts as installed
    if ! keep_release eza-community/eza "${RELEASE_BIN_DIR}/eza"; then
        install_github_binary eza-community/eza "^eza_${rust_arch}-unknown-linux-gnu\\.tar\\.gz$" eza
    fi

    if ! keep_release dandavison/delta "${RELEASE_BIN_DIR}/delta"; then
        install_github_binary dandavison/delta "^delta-.*-${rust_arch}-unknown-linux-gnu\\.tar\\.gz$" delta
    fi

    # starship publishes aarch64 builds for musl only; the static binary runs on any Ubuntu
    if ! keep_release starship/starship "${RELEASE_BIN_DIR}/starship"; then
        install_github_binary starship/starship "^starship-${rust_arch}-unknown-linux-musl\\.tar\\.gz$" starship
    fi

    # apt's yq is a different tool, and apt has no actionlint
    if ! keep_release mikefarah/yq "${RELEASE_BIN_DIR}/yq"; then
        install_github_binary mikefarah/yq "^yq_linux_${arch}\\.tar\\.gz$" yq "yq_linux_${arch}"
    fi

    if ! keep_release rhysd/actionlint "${RELEASE_BIN_DIR}/actionlint"; then
        install_github_binary rhysd/actionlint "^actionlint_.*_linux_${arch}\\.tar\\.gz$" actionlint
    fi
}

function install_neovim_for_ubuntu() {
    # 24.04's apt has 0.9 (26.04: 0.11); the vimrc's native LSP setup needs 0.11
    local current tmp_dir arch
    current="$(command -v nvim &> /dev/null && nvim --version | head -n1 || echo 0)"
    current="${current#NVIM v}"
    if keep_min_version Neovim "${current}" "${NVIM_MIN_VERSION}" ||
        release_is_latest neovim/neovim "${NVIM_ROOT}/bin/nvim"; then
        return
    fi

    arch="$(ubuntu_arch nvim)"
    tmp_dir="$(mktemp -d "${WORK_DIR}/XXXXXX")"
    github_release_asset neovim/neovim "^nvim-linux-${arch}\\.tar\\.gz$" "${tmp_dir}/nvim.tar.gz"
    echo "Installing Neovim ${RELEASE_TAG} to ${NVIM_ROOT}..."
    sudo rm -rf "${NVIM_ROOT}"
    sudo mkdir -p "${NVIM_ROOT}"
    sudo tar -C "${NVIM_ROOT}" --strip-components=1 -xzf "${tmp_dir}/nvim.tar.gz"
    sudo ln -sf "${NVIM_ROOT}/bin/nvim" "${RELEASE_BIN_DIR}/nvim"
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

# For --only cloud, which runs no install_pkgs_for_ubuntu
function refresh_cloud_apt_repos() {
    add_cloud_apt_repos
    sudo apt-get update -y
}

# The apt repos were added before the apt-get update of an earlier step
function install_cloud_pkgs_for_ubuntu() {
    apt_install packages/apt-cloud-packages.txt
}

function install_aws_cli_for_ubuntu() {
    # No apt repo; AWS's installer keeps the CLI in AWS_CLI_ROOT and links it into RELEASE_BIN_DIR.
    # AWS publishes a PGP signature but no checksum, so like the uv installer this relies on HTTPS.
    if [[ -x "${RELEASE_BIN_DIR}/aws" ]] && keep_installed "AWS CLI"; then
        return
    fi

    local arch tmp_dir
    arch="$(ubuntu_arch rust)"
    tmp_dir="$(mktemp -d "${WORK_DIR}/XXXXXX")"
    echo "Installing the latest AWS CLI v2 to ${AWS_CLI_ROOT}..."
    curl "${CURL_RETRY[@]}" -fsSL -o "${tmp_dir}/awscliv2.zip" \
        "https://awscli.amazonaws.com/awscli-exe-linux-${arch}.zip"
    unzip -q "${tmp_dir}/awscliv2.zip" -d "${tmp_dir}"
    # --update replaces an existing install instead of failing on it
    sudo "${tmp_dir}/aws/install" --bin-dir "${RELEASE_BIN_DIR}" --install-dir "${AWS_CLI_ROOT}" --update
}

####### macOS #######

function load_brew_env() {
    local brew_bin
    for brew_bin in /opt/homebrew/bin/brew /usr/local/bin/brew; do
        if [ -x "${brew_bin}" ]; then
            eval "$("${brew_bin}" shellenv)"
            return
        fi
    done
}

# One brew bundle of the Brewfiles $@ (stdin without any). Without --upgrade only install what is
# missing, like winget import --no-upgrade; an explicit --upgrade also wins over
# HOMEBREW_BUNDLE_NO_UPGRADE
function brew_bundle() {
    if ((UPGRADE == 1)); then
        cat "$@" | brew bundle install --upgrade --file=-
    else
        # greedy only matters to upgrades, and brew installs a cask that has it on its own, after
        # the batch whose downloads run concurrently
        cat "$@" | sed 's/, greedy: true$//' | brew bundle install --no-upgrade --file=-
    fi
}

# Homebrew itself; with --upgrade also its package lists
function setup_brew() {
    # brew may be installed but not on PATH yet (e.g. /opt/homebrew on a fresh shell)
    load_brew_env
    if ! command -v brew &> /dev/null; then
        echo "Homebrew not found, installing..."
        /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
        load_brew_env
    fi

    if ((UPGRADE == 1)); then
        brew update
    fi
}

function install_brew_basics_for_darwin() {
    setup_brew
    # Go and uv first, so the Go tools build while the rest installs; upgrading go now also keeps
    # the later brew bundle from replacing it during that build. zsh for change_default_shell_to_zsh
    grep -E '^brew "(go|uv|zsh)"$' packages/Brewfile | brew_bundle
}

function install_pkgs_for_darwin() {
    # One brew bundle installs everything in one batch, so the cloud casks download alongside
    local brewfiles=(packages/Brewfile)
    if ((CLOUD == 1)); then
        brewfiles+=(packages/Brewfile.cloud)
    fi
    # claude-code@latest conflicts with the claude-code cask that an older Brewfile installed
    if brew list --cask claude-code &> /dev/null; then
        echo "Replacing the claude-code cask with claude-code@latest..."
        brew uninstall --cask claude-code
    fi
    brew_bundle "${brewfiles[@]}"
}

# --only go
function install_go_for_darwin() {
    setup_brew
    grep -E '^brew "go"$' packages/Brewfile | brew_bundle
}

# --only cloud
function install_cloud_pkgs_for_darwin() {
    setup_brew
    brew_bundle packages/Brewfile.cloud
}

####### Python, install.py and the background Go tools build #######

# Set up Python, then build the Go tools (install.py -t) in the background, so the compile runs
# while later steps install packages; wait_go_tools prints its output
function start_go_tools() {
    # No argument: uv reads the version from .python-version
    uv python install --default
    # Sync once up front, so install.py runs never sync .venv at the same time; runtime
    # deps only, and --inexact keeps the dev group that the first make lint/test/check adds
    uv sync --locked --no-dev --inexact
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

# --only go: no other step to run meanwhile, so the Go tools build in the foreground
function run_go_tools() {
    install_py -t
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
    local zsh_path
    zsh_path="$(command -v zsh)"

    if ! grep -qxF "${zsh_path}" /etc/shells; then
        echo "Adding ${zsh_path} to /etc/shells..."
        echo "${zsh_path}" | sudo tee -a /etc/shells > /dev/null
    fi

    if [ "$(login_shell)" != "${zsh_path}" ]; then
        echo "Changing default shell to ${zsh_path}..."
        # Unlike plain chsh, sudo asks for no password while it has one cached
        sudo chsh -s "${zsh_path}" "$(id -un)"
    else
        echo "Default shell is already ${zsh_path}, skip chsh"
    fi
}

####### Plan and main #######

# Every step goes in STEPS, so the plan printed up front matches what runs
function plan_steps() {
    local missing="Install missing" latest="Install" go_tools
    if ((UPGRADE == 1)); then
        missing="Install and upgrade" latest="Install the latest"
    fi
    local ubuntu_cloud=(
        "install_cloud_pkgs_for_ubuntu|${missing} az, gcloud, terraform (vendor apt repos)"
        "install_aws_cli_for_ubuntu|${latest} AWS CLI (official installer)"
    )

    case "${ONLY}:${DETECTED_OS}" in
        go:Darwin) STEPS=("install_go_for_darwin|${missing} Go (packages/Brewfile)") ;;
        go:Linux) STEPS=("install_go_for_ubuntu|${latest} Go (go.dev)") ;;
        cloud:Darwin) STEPS=("install_cloud_pkgs_for_darwin|${missing} cloud CLIs (packages/Brewfile.cloud)") ;;
        cloud:Linux) STEPS=("refresh_cloud_apt_repos|Add and refresh the cloud apt repos" "${ubuntu_cloud[@]}") ;;
    esac
    if [[ "${ONLY}" == go ]]; then
        STEPS+=("run_go_tools|${missing} Go tools (install.py -t)")
    fi
    if [[ -n "${ONLY}" ]]; then
        return
    fi

    # Steps from start_go_tools to wait_go_tools run while the Go tools compile. The login shell
    # changes early: it can ask for a password, which should not wait until everything is installed
    # (caching it up front does not help, since brew resets sudo's cached credentials)
    local shell="change_default_shell_to_zsh|Make zsh the default shell"
    local dotfiles="link_dotfiles|Run install.py (dotfiles, git repos)"
    go_tools="Set up Python, then start building the Go tools in the background (install.py -t)"
    case "${DETECTED_OS}" in
        Darwin)
            local listed="packages/Brewfile"
            if ((CLOUD == 1)); then
                listed+=" + Brewfile.cloud"
            fi
            STEPS=(
                "install_brew_basics_for_darwin|${missing} Homebrew, Go, uv and zsh"
                "${shell}"
                "start_go_tools|${go_tools}"
                "${dotfiles}"
                "install_pkgs_for_darwin|${missing} Homebrew packages (${listed})"
            )
            ;;
        Linux)
            local apt="apt packages and uv"
            if ((CLOUD == 1)); then
                apt+=" (adds the cloud apt repos)"
            fi
            STEPS=(
                "install_pkgs_for_ubuntu|${missing} ${apt}"
                "${shell}"
                "link_debian_renamed_tools|Link fdfind / batcat as fd / bat"
                "install_go_for_ubuntu|Bootstrap Go"
                "start_go_tools|${go_tools}"
                "${dotfiles}"
                "install_release_tools_for_ubuntu|${latest} fzf, eza, delta, starship, yq, actionlint (GitHub releases)"
                "install_neovim_for_ubuntu|${latest} Neovim (GitHub release)"
            )
            if ((CLOUD == 1)); then
                STEPS+=("${ubuntu_cloud[@]}")
            fi
            # macOS gets its fonts from the Brewfile
            STEPS+=("install_fonts|Run install.py (fonts)")
            ;;
    esac
    STEPS+=("wait_go_tools|Wait for the Go tools build")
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
    cd "$(dirname "${BASH_SOURCE[0]}")"
    WORK_DIR="$(mktemp -d)"
    trap on_exit EXIT

    detect_os
    load_env
    read_catalog
    read_versions
    if ((LIST == 1)); then
        heading "==> App-env-installer: what gets installed on ${OS_LABEL}"
        show_packages
        return
    fi
    plan_steps

    local before=("${ITEM_VERSIONS[@]}")
    local mode="install" hint=" Open a new terminal to load the shell config."
    if ((UPGRADE == 1)); then
        mode="upgrade"
    fi
    if [[ -n "${ONLY}" ]]; then
        mode+=" only ${ONLY}" hint=""
    fi
    heading "==> App-env-installer: ${mode} on ${OS_LABEL}"
    show_packages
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
