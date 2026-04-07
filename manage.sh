#!/usr/bin/env bash
#
# manage.sh — Management script for BC→VPS Private Sharing Dashboard
#
# Usage:
#   ./manage.sh install       Set up Python venv and install dependencies
#   ./manage.sh start         Launch local Streamlit dashboard
#   ./manage.sh stop          Stop the Streamlit process
#   ./manage.sh test          Run unit tests on cost calculator
#   ./manage.sh validate      Check Snowflake connectivity, SSA accounts, TSS status
#   ./manage.sh deploy-sis    Deploy Streamlit app to Snowflake (SiS)
#   ./manage.sh calc [args]   Run CLI cost calculator with optional arguments
#   ./manage.sh help          Show this help message
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${SCRIPT_DIR}/.venv"
PID_FILE="${SCRIPT_DIR}/.streamlit.pid"
APP_FILE="${SCRIPT_DIR}/streamlit_app.py"
SIS_FILE="${SCRIPT_DIR}/streamlit_sis.py"
CALC_FILE="${SCRIPT_DIR}/cost_calculator.py"
TEST_FILE="${SCRIPT_DIR}/test_calculator.py"
REQ_FILE="${SCRIPT_DIR}/requirements.txt"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

info()  { echo -e "${BLUE}[INFO]${NC}  $*"; }
ok()    { echo -e "${GREEN}[OK]${NC}    $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC}  $*"; }
err()   { echo -e "${RED}[ERROR]${NC} $*"; }

# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------
cmd_install() {
    info "Creating Python virtual environment at ${VENV_DIR}"
    python3 -m venv "${VENV_DIR}"
    source "${VENV_DIR}/bin/activate"

    info "Upgrading pip"
    pip install --quiet --upgrade pip

    info "Installing dependencies from ${REQ_FILE}"
    pip install --quiet -r "${REQ_FILE}"

    ok "Installation complete. Activate with: source ${VENV_DIR}/bin/activate"
}

# ---------------------------------------------------------------------------
# start
# ---------------------------------------------------------------------------
cmd_start() {
    if [ -f "${PID_FILE}" ]; then
        local old_pid
        old_pid=$(cat "${PID_FILE}")
        if kill -0 "${old_pid}" 2>/dev/null; then
            warn "Streamlit already running (PID ${old_pid}). Use './manage.sh stop' first."
            return 1
        else
            rm -f "${PID_FILE}"
        fi
    fi

    if [ ! -d "${VENV_DIR}" ]; then
        warn "Virtual environment not found. Running install first..."
        cmd_install
    fi

    source "${VENV_DIR}/bin/activate"

    info "Starting Streamlit dashboard..."
    nohup streamlit run "${APP_FILE}" \
        --server.port 8501 \
        --server.headless true \
        --browser.gatherUsageStats false \
        > "${SCRIPT_DIR}/streamlit.log" 2>&1 &

    local pid=$!
    echo "${pid}" > "${PID_FILE}"
    sleep 2

    if kill -0 "${pid}" 2>/dev/null; then
        ok "Streamlit running at http://localhost:8501 (PID ${pid})"
        ok "Logs: ${SCRIPT_DIR}/streamlit.log"
    else
        err "Streamlit failed to start. Check ${SCRIPT_DIR}/streamlit.log"
        rm -f "${PID_FILE}"
        return 1
    fi
}

# ---------------------------------------------------------------------------
# stop
# ---------------------------------------------------------------------------
cmd_stop() {
    if [ ! -f "${PID_FILE}" ]; then
        warn "No PID file found. Streamlit may not be running."
        # Try to find and kill anyway
        local pids
        pids=$(pgrep -f "streamlit run ${APP_FILE}" 2>/dev/null || true)
        if [ -n "${pids}" ]; then
            info "Found Streamlit process(es): ${pids}"
            echo "${pids}" | xargs kill 2>/dev/null || true
            ok "Streamlit stopped."
        else
            info "No Streamlit processes found."
        fi
        return 0
    fi

    local pid
    pid=$(cat "${PID_FILE}")

    if kill -0 "${pid}" 2>/dev/null; then
        info "Stopping Streamlit (PID ${pid})..."
        kill "${pid}"
        sleep 1
        # Force kill if still running
        if kill -0 "${pid}" 2>/dev/null; then
            kill -9 "${pid}" 2>/dev/null || true
        fi
        ok "Streamlit stopped."
    else
        info "Process ${pid} not running."
    fi

    rm -f "${PID_FILE}"
}

# ---------------------------------------------------------------------------
# test
# ---------------------------------------------------------------------------
cmd_test() {
    if [ ! -d "${VENV_DIR}" ]; then
        warn "Virtual environment not found. Running install first..."
        cmd_install
    fi

    source "${VENV_DIR}/bin/activate"

    info "Running unit tests..."
    python -m pytest "${TEST_FILE}" -v --tb=short

    ok "All tests passed."
}

# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------
cmd_validate() {
    info "Validating environment..."

    # Check Python
    if command -v python3 &>/dev/null; then
        ok "Python3: $(python3 --version)"
    else
        err "Python3 not found"
        return 1
    fi

    # Check venv
    if [ -d "${VENV_DIR}" ]; then
        ok "Virtual environment exists at ${VENV_DIR}"
    else
        warn "Virtual environment not found. Run './manage.sh install'"
    fi

    # Check files
    for f in "${APP_FILE}" "${SIS_FILE}" "${CALC_FILE}" "${TEST_FILE}" "${REQ_FILE}"; do
        if [ -f "${f}" ]; then
            ok "Found: $(basename "${f}")"
        else
            err "Missing: $(basename "${f}")"
        fi
    done

    # Check Snowflake CLI
    if command -v snow &>/dev/null; then
        ok "Snowflake CLI (snow) available"
    else
        warn "Snowflake CLI (snow) not found. SiS deployment will not work."
    fi

    # Run calculator smoke test
    info "Running calculator smoke test..."
    if [ -d "${VENV_DIR}" ]; then
        source "${VENV_DIR}/bin/activate"
    fi
    python3 "${CALC_FILE}" --rows 1000000 --columns 100 >/dev/null 2>&1
    if [ $? -eq 0 ]; then
        ok "Calculator runs successfully"
    else
        err "Calculator smoke test failed"
        return 1
    fi

    # Try Snowflake connectivity
    info "Checking Snowflake connectivity..."
    if command -v snow &>/dev/null; then
        if snow connection test 2>/dev/null; then
            ok "Snowflake connection successful"

            info "Checking for SSA accounts..."
            snow sql -q "SHOW GLOBAL ACCOUNTS LIKE '%AUTO_FULFILLMENT_AREA%' IN ORGANIZATION" 2>/dev/null && \
                ok "SSA query executed (check output for accounts)" || \
                warn "SSA query failed (may need ORGADMIN role)"
        else
            warn "Snowflake connection test failed. Check your connection config."
        fi
    else
        warn "Skipping Snowflake connectivity check (snow CLI not installed)"
    fi

    echo ""
    ok "Validation complete."
}

# ---------------------------------------------------------------------------
# deploy-sis
# ---------------------------------------------------------------------------
cmd_deploy_sis() {
    info "Deploying Streamlit app to Snowflake (Streamlit in Snowflake)..."

    if ! command -v snow &>/dev/null; then
        err "Snowflake CLI (snow) not found. Install: pip install snowflake-cli"
        return 1
    fi

    warn "SiS deployment requires:"
    warn "  1. A Snowflake stage to upload the app"
    warn "  2. CREATE STREAMLIT privilege"
    warn ""

    local db schema stage
    read -rp "Database [SHARING_TOOLS]: " db
    db="${db:-SHARING_TOOLS}"
    read -rp "Schema [PUBLIC]: " schema
    schema="${schema:-PUBLIC}"
    stage="${db}.${schema}.STREAMLIT_STAGE"

    info "Creating stage ${stage} (if not exists)..."
    snow sql -q "CREATE STAGE IF NOT EXISTS ${stage}" || {
        err "Failed to create stage"; return 1;
    }

    info "Uploading files to stage..."
    snow sql -q "PUT file://${SIS_FILE} @${stage}/ AUTO_COMPRESS=FALSE OVERWRITE=TRUE"
    snow sql -q "PUT file://${CALC_FILE} @${stage}/ AUTO_COMPRESS=FALSE OVERWRITE=TRUE"

    info "Creating Streamlit app..."
    snow sql -q "
        CREATE OR REPLACE STREAMLIT ${db}.${schema}.BC_VPS_SHARING_MONITOR
            ROOT_LOCATION = '@${stage}'
            MAIN_FILE = 'streamlit_sis.py'
            QUERY_WAREHOUSE = 'COMPUTE_WH'
            COMMENT = 'BC to VPS Private Sharing Cost Monitor'
    " || {
        err "Failed to create Streamlit app"; return 1;
    }

    ok "Streamlit app deployed: ${db}.${schema}.BC_VPS_SHARING_MONITOR"
    info "Open in Snowsight to access the dashboard."
}

# ---------------------------------------------------------------------------
# calc (CLI calculator passthrough)
# ---------------------------------------------------------------------------
cmd_calc() {
    if [ -d "${VENV_DIR}" ]; then
        source "${VENV_DIR}/bin/activate"
    fi
    python3 "${CALC_FILE}" "$@"
}

# ---------------------------------------------------------------------------
# help
# ---------------------------------------------------------------------------
cmd_help() {
    cat <<'USAGE'
BC → VPS Private Sharing Management Script
===========================================

Usage: ./manage.sh <command> [options]

Commands:
  install       Set up Python virtual environment and install dependencies
  start         Launch local Streamlit dashboard (port 8501)
  stop          Stop the running Streamlit dashboard
  test          Run unit tests on cost calculator
  validate      Check environment, files, Snowflake connectivity, SSA accounts
  deploy-sis    Deploy Streamlit app to Snowflake (Streamlit in Snowflake)
  calc [args]   Run CLI cost calculator (pass --help for options)
  help          Show this help message

Examples:
  ./manage.sh install
  ./manage.sh start
  ./manage.sh test
  ./manage.sh calc --rows 80000000 --columns 2500 --change-rate 5
  ./manage.sh validate
  ./manage.sh deploy-sis

USAGE
}

# ---------------------------------------------------------------------------
# Main dispatcher
# ---------------------------------------------------------------------------
case "${1:-help}" in
    install)    cmd_install ;;
    start)      cmd_start ;;
    stop)       cmd_stop ;;
    test)       cmd_test ;;
    validate)   cmd_validate ;;
    deploy-sis) cmd_deploy_sis ;;
    calc)       shift; cmd_calc "$@" ;;
    help|--help|-h) cmd_help ;;
    *)
        err "Unknown command: $1"
        cmd_help
        exit 1
        ;;
esac
