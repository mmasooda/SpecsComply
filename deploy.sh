#!/bin/bash
# ============================================================
# Simplex Compliance Engine — Deploy to Production
# ============================================================
# Usage:
#   ./deploy.sh status     — Show pending changes (not yet pushed)
#   ./deploy.sh diff       — Show detailed diff of pending changes
#   ./deploy.sh test       — Run local health checks before deploying
#   ./deploy.sh push       — Push tested changes to production VPS
#   ./deploy.sh log        — View the detailed change log
#   ./deploy.sh log-add    — Add a new entry to the change log
# ============================================================

set -euo pipefail

PROJECT_DIR="/Users/mmasooda/compliance"
LOG_FILE="$PROJECT_DIR/detailedlog.txt"

# ── Production server config (edit these) ──
PROD_HOST="${PROD_HOST:-root@74.208.78.63}"           # e.g. user@your-vps-ip
PROD_DIR="${PROD_DIR:-/root/compliance}"   # path on production server
PROD_SSH_KEY="${PROD_SSH_KEY:-}"          # optional: path to SSH key

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'

cd "$PROJECT_DIR"

case "${1:-help}" in

  status)
    echo -e "${BLUE}=== Pending Changes (since last commit) ===${NC}"
    git status --short
    echo ""
    echo -e "${BLUE}=== Recent Commits (unpushed) ===${NC}"
    git log --oneline -10
    echo ""
    echo -e "${YELLOW}Tip: Run './deploy.sh diff' for detailed changes${NC}"
    ;;

  diff)
    echo -e "${BLUE}=== Staged + Unstaged Changes ===${NC}"
    git diff HEAD
    echo ""
    echo -e "${BLUE}=== Untracked Files ===${NC}"
    git status --short | grep "^??" || echo "(none)"
    ;;

  test)
    echo -e "${BLUE}=== Running Local Health Checks ===${NC}"
    echo -n "Docker containers: "
    RUNNING=$(docker ps --filter "name=compliance" --format "{{.Names}}: {{.Status}}" 2>/dev/null | wc -l)
    if [ "$RUNNING" -ge 5 ]; then
      echo -e "${GREEN}$RUNNING running${NC}"
    else
      echo -e "${RED}Only $RUNNING running (expected 6)${NC}"
    fi

    docker ps --filter "name=compliance" --format "  {{.Names}}: {{.Status}}" 2>/dev/null

    echo ""
    echo -n "Web UI (port 8080): "
    HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" http://localhost:8080 2>/dev/null || echo "000")
    if [ "$HTTP_CODE" = "200" ]; then
      echo -e "${GREEN}OK (HTTP $HTTP_CODE)${NC}"
    else
      echo -e "${RED}FAIL (HTTP $HTTP_CODE)${NC}"
    fi

    echo -n "API Health: "
    HEALTH=$(curl -s http://localhost:8080/api/health 2>/dev/null || echo '{"status":"fail"}')
    if echo "$HEALTH" | grep -q '"ok"'; then
      echo -e "${GREEN}OK${NC}"
    else
      echo -e "${RED}FAIL — $HEALTH${NC}"
    fi

    echo -n "Ollama (port 11434): "
    OLLAMA_CODE=$(curl -s -o /dev/null -w "%{http_code}" http://localhost:11434 2>/dev/null || echo "000")
    if [ "$OLLAMA_CODE" = "200" ]; then
      echo -e "${GREEN}OK (HTTP $OLLAMA_CODE)${NC}"
    else
      echo -e "${YELLOW}Not reachable (HTTP $OLLAMA_CODE)${NC}"
    fi

    echo ""
    echo -e "${GREEN}=== All checks done ===${NC}"
    ;;

  push)
    if [ -z "$PROD_HOST" ]; then
      echo -e "${RED}ERROR: PROD_HOST not set.${NC}"
      echo ""
      echo "Set production server before pushing:"
      echo "  export PROD_HOST=user@your-vps-ip"
      echo "  export PROD_DIR=/opt/compliance"
      echo "  export PROD_SSH_KEY=~/.ssh/id_rsa  (optional)"
      echo ""
      echo "Then run: ./deploy.sh push"
      exit 1
    fi

    echo -e "${YELLOW}=== Pre-deploy checks ===${NC}"
    "$0" test
    echo ""

    # Build rsync command
    SSH_CMD="ssh"
    if [ -n "$PROD_SSH_KEY" ]; then
      SSH_CMD="ssh -i $PROD_SSH_KEY"
    fi

    # List what will be synced
    echo -e "${BLUE}=== Files to sync ===${NC}"
    rsync -avnc --delete \
      --exclude='.git/' \
      --exclude='.env' \
      --exclude='__pycache__/' \
      --exclude='*.pyc' \
      --exclude='.DS_Store' \
      -e "$SSH_CMD" \
      "$PROJECT_DIR/" "$PROD_HOST:$PROD_DIR/" 2>/dev/null | head -50

    echo ""
    echo -e "${YELLOW}Push these changes to $PROD_HOST:$PROD_DIR? [y/N]${NC}"
    read -r CONFIRM
    if [ "$CONFIRM" != "y" ] && [ "$CONFIRM" != "Y" ]; then
      echo "Aborted."
      exit 0
    fi

    echo -e "${BLUE}=== Syncing files to production ===${NC}"
    rsync -avz --delete \
      --exclude='.git/' \
      --exclude='.env' \
      --exclude='__pycache__/' \
      --exclude='*.pyc' \
      --exclude='.DS_Store' \
      -e "$SSH_CMD" \
      "$PROJECT_DIR/" "$PROD_HOST:$PROD_DIR/"

    echo ""
    echo -e "${BLUE}=== Restarting production containers ===${NC}"
    $SSH_CMD "$PROD_HOST" "cd $PROD_DIR && docker compose -f docker-compose.production.yml up -d --build compliance-api"

    echo ""
    echo -e "${GREEN}=== Deploy complete! ===${NC}"

    # Update log
    TIMESTAMP=$(date '+%Y-%m-%d %H:%M')
    echo "--- Deploy to Production ---" >> "$LOG_FILE"
    echo "Date:    $TIMESTAMP" >> "$LOG_FILE"
    echo "Target:  $PROD_HOST:$PROD_DIR" >> "$LOG_FILE"
    echo "Status:  PUSHED TO PRODUCTION" >> "$LOG_FILE"
    echo "--------------------------------------------------------------------------------" >> "$LOG_FILE"
    echo "" >> "$LOG_FILE"
    ;;

  log)
    cat "$LOG_FILE"
    ;;

  log-add)
    echo -e "${BLUE}Adding new log entry...${NC}"
    TIMESTAMP=$(date '+%Y-%m-%d %H:%M')
    ENTRY_NUM=$(grep -c "^--- Entry" "$LOG_FILE" 2>/dev/null || echo 0)
    ENTRY_NUM=$((ENTRY_NUM + 1))

    echo -n "Change summary (one line): "
    read -r SUMMARY
    echo -n "Files changed (comma-separated): "
    read -r FILES
    echo -n "Details: "
    read -r DETAILS
    echo -n "Tested? [y/n]: "
    read -r TESTED_YN

    TESTED="NO"
    [ "$TESTED_YN" = "y" ] || [ "$TESTED_YN" = "Y" ] && TESTED="YES"

    cat >> "$LOG_FILE" <<ENTRY
--- Entry #$ENTRY_NUM ---
Date:    $TIMESTAMP
Author:  Manual
Change:  $SUMMARY
Files:   $FILES
Details:
  $DETAILS
Status:  APPLIED LOCALLY | NOT PUSHED TO PRODUCTION
Tested:  $TESTED
--------------------------------------------------------------------------------

ENTRY
    echo -e "${GREEN}Entry #$ENTRY_NUM added to log.${NC}"
    ;;

  help|*)
    echo "Simplex Compliance Engine — Deploy Tool"
    echo ""
    echo "Usage: ./deploy.sh <command>"
    echo ""
    echo "Commands:"
    echo "  status    Show pending changes"
    echo "  diff      Show detailed diff"
    echo "  test      Run local health checks"
    echo "  push      Push to production VPS"
    echo "  log       View change log"
    echo "  log-add   Add a log entry manually"
    echo ""
    echo "Before first push, configure production:"
    echo "  export PROD_HOST=user@your-vps-ip"
    echo "  export PROD_DIR=/opt/compliance"
    ;;

esac
