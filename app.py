#!/usr/bin/env python3
"""Claude Code Monitor - Real-time monitoring dashboard for Claude Code CLI."""

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

app = FastAPI(title="Claude Code Monitor")

CLAUDE_DIR = Path.home() / ".claude"
STATS_FILE = CLAUDE_DIR / "stats-cache.json"
PROJECTS_DIR = CLAUDE_DIR / "projects"

# Claude API pricing (USD per million tokens) - Jan 2026
MODEL_PRICING = {
    "claude-opus-4-5-20251101": {"input": 5.0, "output": 25.0, "cache_read": 0.5, "cache_write": 6.25},
    "claude-opus-4-5-thinking": {"input": 5.0, "output": 25.0, "cache_read": 0.5, "cache_write": 6.25},
    "claude-sonnet-4-5-20250929": {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75},
    "claude-sonnet-4-5-thinking": {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75},
    "claude-haiku-4-5": {"input": 1.0, "output": 5.0, "cache_read": 0.1, "cache_write": 1.25},
}
DEFAULT_PRICING = {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75}


def calculate_cost(model: str, usage: dict) -> float:
    """Calculate cost in USD for model usage."""
    pricing = MODEL_PRICING.get(model, DEFAULT_PRICING)
    input_tokens = usage.get("inputTokens", 0) or usage.get("input_tokens", 0)
    output_tokens = usage.get("outputTokens", 0) or usage.get("output_tokens", 0)
    cache_read = usage.get("cacheReadInputTokens", 0) or usage.get("cache_read_input_tokens", 0)
    cache_write = usage.get("cacheCreationInputTokens", 0) or usage.get("cache_creation_input_tokens", 0)

    cost = (
        (input_tokens / 1_000_000) * pricing["input"] +
        (output_tokens / 1_000_000) * pricing["output"] +
        (cache_read / 1_000_000) * pricing["cache_read"] +
        (cache_write / 1_000_000) * pricing["cache_write"]
    )
    return round(cost, 4)


def parse_session_tokens(session_file: Path) -> dict:
    """Parse session file to get token usage."""
    result = {"input_tokens": 0, "output_tokens": 0, "cache_read": 0, "cache_write": 0, "model": None, "messages": 0}
    try:
        with open(session_file, 'r') as f:
            for line in f:
                try:
                    msg = json.loads(line)
                    if msg.get("type") == "assistant":
                        result["messages"] += 1
                        usage = msg.get("message", {}).get("usage", {})
                        result["input_tokens"] += usage.get("input_tokens", 0)
                        result["output_tokens"] += usage.get("output_tokens", 0)
                        result["cache_read"] += usage.get("cache_read_input_tokens", 0)
                        result["cache_write"] += usage.get("cache_creation_input_tokens", 0)
                        if not result["model"]:
                            result["model"] = msg.get("message", {}).get("model")
                except:
                    continue
    except:
        pass
    return result


def get_daily_usage(stats: dict) -> list[dict]:
    """Get daily usage with calculated costs."""
    daily_tokens = stats.get("dailyModelTokens", [])
    daily_activity = {d["date"]: d for d in stats.get("dailyActivity", [])}

    result = []
    for day in daily_tokens[-14:]:  # Last 14 days
        date = day["date"]
        tokens_by_model = day.get("tokensByModel", {})
        total_tokens = sum(tokens_by_model.values())

        # Estimate cost (simplified - assumes mostly input tokens)
        day_cost = 0.0
        for model, tokens in tokens_by_model.items():
            pricing = MODEL_PRICING.get(model, DEFAULT_PRICING)
            day_cost += (tokens / 1_000_000) * pricing["input"]

        activity = daily_activity.get(date, {})
        result.append({
            "date": date,
            "tokens": total_tokens,
            "cost": round(day_cost, 4),
            "messages": activity.get("messageCount", 0),
            "sessions": activity.get("sessionCount", 0),
            "models": list(tokens_by_model.keys()),
        })
    return result


def get_today_usage_from_sessions() -> dict:
    """Compute today's usage by parsing session files modified today."""
    today = datetime.now().strftime("%Y-%m-%d")
    today_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    # Track per-model usage
    model_tokens = {}  # model -> {input, output, cache_read, cache_write}
    messages = 0
    sessions = 0

    if not PROJECTS_DIR.exists():
        return {"date": today, "tokens": 0, "cost": 0, "messages": 0, "sessions": 0, "models": [], "model_breakdown": {}}

    for project_dir in PROJECTS_DIR.iterdir():
        if not project_dir.is_dir():
            continue
        for session_file in project_dir.glob("*.jsonl"):
            stat = session_file.stat()
            if stat.st_mtime < today_start:
                continue

            sessions += 1
            try:
                with open(session_file, 'r') as f:
                    for line in f:
                        try:
                            msg = json.loads(line)
                            ts = msg.get("timestamp", "")
                            if not ts.startswith(today):
                                continue
                            if msg.get("type") == "assistant":
                                messages += 1
                                usage = msg.get("message", {}).get("usage", {})
                                model = msg.get("message", {}).get("model", "unknown")

                                if model not in model_tokens:
                                    model_tokens[model] = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}

                                model_tokens[model]["input"] += usage.get("input_tokens", 0)
                                model_tokens[model]["output"] += usage.get("output_tokens", 0)
                                model_tokens[model]["cache_read"] += usage.get("cache_read_input_tokens", 0)
                                model_tokens[model]["cache_write"] += usage.get("cache_creation_input_tokens", 0)
                        except:
                            continue
            except:
                continue

    # Calculate totals and cost
    all_tokens = 0
    total_cost = 0.0
    model_breakdown = {}

    for model, tokens in model_tokens.items():
        model_total = tokens["input"] + tokens["output"] + tokens["cache_read"] + tokens["cache_write"]
        all_tokens += model_total

        pricing = MODEL_PRICING.get(model, DEFAULT_PRICING)
        cost = (
            (tokens["input"] / 1_000_000) * pricing["input"] +
            (tokens["output"] / 1_000_000) * pricing["output"] +
            (tokens["cache_read"] / 1_000_000) * pricing["cache_read"] +
            (tokens["cache_write"] / 1_000_000) * pricing["cache_write"]
        )
        total_cost += cost

        model_breakdown[model] = {
            "inputTokens": tokens["input"],
            "outputTokens": tokens["output"],
            "cacheReadInputTokens": tokens["cache_read"],
            "cacheCreationInputTokens": tokens["cache_write"],
            "cost": round(cost, 4),
        }

    return {
        "date": today,
        "tokens": all_tokens,
        "cost": round(total_cost, 4),
        "messages": messages,
        "sessions": sessions,
        "models": list(model_tokens.keys()),
        "model_breakdown": model_breakdown,
    }


class SessionActivity(BaseModel):
    session_id: str
    project: str
    project_short: str
    last_modified: str
    size_kb: float
    is_active: bool = False
    status: str = "idle"  # working, waiting_input, idle
    current_activity: Optional[str] = None
    last_tool: Optional[str] = None
    last_user_message: Optional[str] = None
    subagent_detail: Optional[str] = None
    waiting_reason: Optional[str] = None
    tokens: Optional[dict] = None
    cost: Optional[float] = None
    model: Optional[str] = None


def get_stats() -> dict:
    if not STATS_FILE.exists():
        return {}
    try:
        with open(STATS_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def get_cli_processes() -> list[dict]:
    """Get only Claude CLI processes (not desktop app noise)."""
    try:
        result = subprocess.run(["ps", "aux"], capture_output=True, text=True, timeout=5)
        processes = []
        for line in result.stdout.strip().split("\n")[1:]:
            parts = line.split(None, 10)
            if len(parts) < 11:
                continue
            cmd = parts[10]

            # Only include actual claude CLI processes
            if parts[10].strip().startswith("claude") and "Claude.app" not in cmd:
                pid = int(parts[1])
                cpu = float(parts[2])
                mem = float(parts[3])

                # Get working directory
                cwd = None
                try:
                    lsof = subprocess.run(
                        ["lsof", "-p", str(pid), "-Fn"],
                        capture_output=True, text=True, timeout=2
                    )
                    for lline in lsof.stdout.split("\n"):
                        if lline.startswith("n") and "projects" in lline and ".jsonl" in lline:
                            path = lline[1:]
                            cwd = path.split("/projects/")[1].split("/")[0].replace("-", "/")
                            break
                except Exception:
                    pass

                processes.append({
                    "pid": pid,
                    "cpu": cpu,
                    "mem": mem,
                    "cwd": cwd
                })
        return processes
    except Exception:
        return []


def parse_session_activity(session_file: Path) -> dict:
    """Parse session file to get current activity."""
    activity = {
        "status": "idle",
        "current_activity": None,
        "last_tool": None,
        "last_user_message": None,
        "subagent_detail": None,
        "waiting_reason": None,
    }

    try:
        # Read last few lines of the session file
        with open(session_file, 'rb') as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 80000))
            content = f.read().decode('utf-8', errors='ignore')

        lines = content.strip().split('\n')
        last_messages = []

        for line in lines[-30:]:  # Last 30 messages for better context
            try:
                msg = json.loads(line)
                last_messages.append(msg)
            except:
                continue

        if not last_messages:
            return activity

        # Check the last message to determine current state
        last_msg = last_messages[-1]
        last_type = last_msg.get("type")

        # If last message is assistant with text (no pending tool), likely waiting for user
        if last_type == "assistant":
            content = last_msg.get("message", {}).get("content", [])
            has_tool_use = False
            last_text = ""

            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict):
                        if block.get("type") == "tool_use":
                            has_tool_use = True
                        elif block.get("type") == "text":
                            last_text = block.get("text", "")

            # If no tool use in last assistant message, Claude is waiting for user input
            if not has_tool_use and last_text:
                activity["status"] = "waiting_input"
                # Extract what Claude is asking/saying
                lines = last_text.strip().split('\n')
                last_line = lines[-1] if lines else ""
                if '?' in last_text[-300:]:
                    activity["waiting_reason"] = "Asking a question"
                    # Try to get the question
                    for line in reversed(lines):
                        if '?' in line:
                            activity["current_activity"] = f"❓ {line[:80]}{'...' if len(line) > 80 else ''}"
                            break
                else:
                    activity["waiting_reason"] = "Waiting for your response"
                    activity["current_activity"] = f"💬 {last_line[:60]}{'...' if len(last_line) > 60 else ''}"

        # Analyze messages for tool activity
        for msg in reversed(last_messages):
            msg_type = msg.get("type")

            # Check for user message
            if msg_type == "user" and not activity["last_user_message"]:
                content = msg.get("message", {}).get("content", "")
                if isinstance(content, str):
                    activity["last_user_message"] = content[:100] + ("..." if len(content) > 100 else "")
                elif isinstance(content, list):
                    for c in content:
                        if isinstance(c, dict) and c.get("type") == "text":
                            text = c.get("text", "")[:100]
                            activity["last_user_message"] = text + ("..." if len(text) >= 100 else "")
                            break

            # Check for assistant activity (only if not already set to waiting)
            if msg_type == "assistant" and activity["status"] != "waiting_input":
                content = msg.get("message", {}).get("content", [])
                if isinstance(content, list):
                    for block in reversed(content):
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            tool_name = block.get("name", "unknown")
                            activity["last_tool"] = tool_name
                            activity["status"] = "working"
                            inp = block.get("input", {})

                            # Detailed activity based on tool
                            if tool_name == "TodoWrite":
                                todos = inp.get("todos", [])
                                in_progress = [t for t in todos if t.get("status") == "in_progress"]
                                if in_progress:
                                    activity["current_activity"] = f"📋 {in_progress[0].get('content', 'Working on task')[:50]}"
                                else:
                                    activity["current_activity"] = "📋 Updating task list"
                            elif tool_name == "Read":
                                file = inp.get("file_path", "").split("/")[-1]
                                activity["current_activity"] = f"📖 Reading {file}"
                            elif tool_name == "Write":
                                file = inp.get("file_path", "").split("/")[-1]
                                activity["current_activity"] = f"✏️ Writing {file}"
                            elif tool_name == "Edit":
                                file = inp.get("file_path", "").split("/")[-1]
                                activity["current_activity"] = f"✏️ Editing {file}"
                            elif tool_name == "Bash":
                                cmd = inp.get("command", "")
                                desc = inp.get("description", "")
                                if desc:
                                    activity["current_activity"] = f"⚡ {desc[:50]}"
                                else:
                                    activity["current_activity"] = f"⚡ $ {cmd[:45]}"
                            elif tool_name == "Task":
                                desc = inp.get("description", "task")
                                agent_type = inp.get("subagent_type", "")
                                prompt = inp.get("prompt", "")
                                if agent_type:
                                    activity["current_activity"] = f"🤖 {agent_type} agent: {desc}"
                                else:
                                    activity["current_activity"] = f"🤖 Subagent: {desc}"
                                if prompt:
                                    # Show more of the prompt
                                    activity["subagent_detail"] = prompt[:120] + ("..." if len(prompt) > 120 else "")
                            elif tool_name == "Grep":
                                pattern = inp.get("pattern", "")
                                activity["current_activity"] = f"🔍 Searching: {pattern[:40]}"
                            elif tool_name == "Glob":
                                pattern = inp.get("pattern", "")
                                activity["current_activity"] = f"📁 Finding: {pattern[:40]}"
                            elif tool_name == "AskUserQuestion":
                                questions = inp.get("questions", [])
                                if questions:
                                    q = questions[0].get("question", "")[:60]
                                    activity["current_activity"] = f"❓ {q}"
                                else:
                                    activity["current_activity"] = "❓ Asking question"
                                activity["status"] = "waiting_input"
                                activity["waiting_reason"] = "Needs your input"
                            elif tool_name in ["WebSearch", "WebFetch", "mcp__web-search-prime__webSearchPrime"]:
                                query = inp.get("query", inp.get("search_query", ""))[:40]
                                activity["current_activity"] = f"🌐 Searching: {query}"
                            elif tool_name.startswith("mcp__"):
                                # MCP tool
                                short_name = tool_name.split("__")[-1]
                                activity["current_activity"] = f"🔌 {short_name}"
                            else:
                                activity["current_activity"] = f"🔧 {tool_name}"
                            break

            # If we found activity, stop looking
            if activity["current_activity"]:
                break

        return activity
    except Exception as e:
        return activity


def get_sessions() -> tuple[list[SessionActivity], list[SessionActivity]]:
    """Get active and recent sessions with activity info."""
    active = []
    recent = []

    if not PROJECTS_DIR.exists():
        return active, recent

    # Get open files
    open_files = set()
    try:
        result = subprocess.run(["lsof", "-c", "claude"], capture_output=True, text=True, timeout=5)
        for line in result.stdout.split("\n"):
            if ".jsonl" in line and "projects" in line:
                for part in line.split():
                    if ".jsonl" in part:
                        open_files.add(part)
                        break
    except:
        pass

    now = datetime.now().timestamp()

    for project_dir in PROJECTS_DIR.iterdir():
        if not project_dir.is_dir():
            continue

        for session_file in project_dir.glob("*.jsonl"):
            stat = session_file.stat()
            file_path = str(session_file)
            is_active = file_path in open_files or (now - stat.st_mtime) < 30

            project_name = project_dir.name.replace("-", "/")
            project_short = project_name.split("/")[-1] if "/" in project_name else project_name

            # Parse activity and tokens for active sessions
            if is_active:
                activity = parse_session_activity(session_file)
                token_data = parse_session_tokens(session_file)
                session_cost = calculate_cost(
                    token_data["model"] or "claude-opus-4-5-20251101",
                    {
                        "input_tokens": token_data["input_tokens"],
                        "output_tokens": token_data["output_tokens"],
                        "cache_read_input_tokens": token_data["cache_read"],
                        "cache_creation_input_tokens": token_data["cache_write"],
                    }
                )
            else:
                activity = {"status": "idle", "current_activity": None, "last_tool": None, "last_user_message": None, "subagent_detail": None, "waiting_reason": None}
                token_data = None
                session_cost = None

            session = SessionActivity(
                session_id=session_file.stem,
                project=project_name,
                project_short=project_short,
                last_modified=datetime.fromtimestamp(stat.st_mtime).strftime("%H:%M:%S"),
                size_kb=round(stat.st_size / 1024, 1),
                is_active=is_active,
                tokens=token_data if is_active else None,
                cost=session_cost,
                model=token_data["model"] if token_data else None,
                **activity
            )

            if is_active:
                active.append(session)
            elif (now - stat.st_mtime) < 86400:
                recent.append(session)

    active.sort(key=lambda x: x.last_modified, reverse=True)
    recent.sort(key=lambda x: x.last_modified, reverse=True)

    return active, recent[:10]


@app.get("/api/stats")
def api_stats():
    stats = get_stats()
    processes = get_cli_processes()
    active_sessions, recent_sessions = get_sessions()

    # Today's usage - compute from session files in real-time
    today_usage = get_today_usage_from_sessions()

    # Merge historical model usage with today's
    model_usage = dict(stats.get("modelUsage", {}))  # Copy
    today_breakdown = today_usage.get("model_breakdown", {})

    for model, today_data in today_breakdown.items():
        if model in model_usage:
            # Add today's tokens to existing model
            model_usage[model] = {
                "inputTokens": model_usage[model].get("inputTokens", 0) + today_data.get("inputTokens", 0),
                "outputTokens": model_usage[model].get("outputTokens", 0) + today_data.get("outputTokens", 0),
                "cacheReadInputTokens": model_usage[model].get("cacheReadInputTokens", 0) + today_data.get("cacheReadInputTokens", 0),
                "cacheCreationInputTokens": model_usage[model].get("cacheCreationInputTokens", 0) + today_data.get("cacheCreationInputTokens", 0),
            }
        else:
            # New model used today
            model_usage[model] = today_data

    # Calculate costs for each model (now includes today)
    model_costs = {}
    total_cost = 0.0
    total_tokens = 0
    for model, usage in model_usage.items():
        cost = calculate_cost(model, usage)
        model_costs[model] = cost
        total_cost += cost
        total_tokens += (
            usage.get("inputTokens", 0) + usage.get("outputTokens", 0) +
            usage.get("cacheReadInputTokens", 0) + usage.get("cacheCreationInputTokens", 0)
        )

    # Get daily usage and add today
    daily_usage = get_daily_usage(stats)
    if today_usage.get("tokens", 0) > 0:
        daily_usage.append({
            "date": today_usage["date"],
            "tokens": today_usage["tokens"],
            "cost": today_usage["cost"],
            "messages": today_usage["messages"],
            "sessions": today_usage["sessions"],
            "models": today_usage["models"],
        })

    # Active sessions total cost
    active_sessions_cost = sum(s.cost or 0 for s in active_sessions)
    active_sessions_tokens = sum(
        (s.tokens.get("input_tokens", 0) + s.tokens.get("output_tokens", 0) +
         s.tokens.get("cache_read", 0) + s.tokens.get("cache_write", 0))
        if s.tokens else 0 for s in active_sessions
    )

    # Calculate averages and projections
    total_sessions_count = stats.get("totalSessions", 0) + today_usage.get("sessions", 0)
    total_messages_count = stats.get("totalMessages", 0) + today_usage.get("messages", 0)
    avg_cost_per_message = total_cost / total_messages_count if total_messages_count > 0 else 0
    avg_cost_per_session = total_cost / total_sessions_count if total_sessions_count > 0 else 0

    # Days since first session for projection
    first_session_date = stats.get("firstSessionDate")
    if first_session_date:
        try:
            first_dt = datetime.fromisoformat(first_session_date.replace("Z", "+00:00"))
            days_active = (datetime.now(first_dt.tzinfo) - first_dt).days + 1
        except:
            days_active = len(daily_usage) or 1
    else:
        days_active = len(daily_usage) or 1

    daily_avg_cost = total_cost / days_active if days_active > 0 else 0

    # Weekly cost calculation (last 7 days from daily_usage)
    weekly_cost = sum(d.get("cost", 0) for d in daily_usage[-7:]) if daily_usage else 0
    weekly_cost += today_usage.get("cost", 0)  # Add today

    # Today's hourly rate
    current_hour = datetime.now().hour
    hours_elapsed = max(current_hour, 1)  # At least 1 hour
    today_hourly_rate = today_usage.get("cost", 0) / hours_elapsed if hours_elapsed > 0 else 0

    # Hourly activity
    hour_counts = stats.get("hourCounts", {})

    return {
        "stats": stats,
        "model_usage": model_usage,
        "processes": processes,
        "active_sessions": [s.model_dump() for s in active_sessions],
        "recent_sessions": [s.model_dump() for s in recent_sessions],
        "model_costs": model_costs,
        "daily_usage": daily_usage,
        "today_usage": today_usage,
        "hour_counts": hour_counts,
        "summary": {
            "is_running": len(active_sessions) > 0,
            "active_count": len(active_sessions),
            "waiting_input": sum(1 for s in active_sessions if s.status == "waiting_input"),
            "total_sessions": total_sessions_count,
            "total_messages": total_messages_count,
            "total_cost": round(total_cost, 2),
            "total_tokens": total_tokens,
            "active_sessions_cost": round(active_sessions_cost, 4),
            "active_sessions_tokens": active_sessions_tokens,
            "first_session": first_session_date,
            "days_active": days_active,
            "avg_cost_per_message": round(avg_cost_per_message, 4),
            "avg_cost_per_session": round(avg_cost_per_session, 2),
            "daily_avg_cost": round(daily_avg_cost, 2),
            "projected_monthly": round(daily_avg_cost * 30, 2),
            "weekly_cost": round(weekly_cost, 2),
            "today_hourly_rate": round(today_hourly_rate, 4),
            "est_weekly": round(daily_avg_cost * 7, 2),
        }
    }


@app.get("/", response_class=HTMLResponse)
def index():
    return """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Claude Code Monitor</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
    <style>
        .pulse { animation: pulse 2s infinite; }
        @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.5; } }
        body { background: linear-gradient(135deg, #0f0f1a 0%, #1a1a2e 100%); min-height: 100vh; }
        .scrollbar-thin::-webkit-scrollbar { width: 4px; height: 4px; }
        .scrollbar-thin::-webkit-scrollbar-track { background: #1f2937; }
        .scrollbar-thin::-webkit-scrollbar-thumb { background: #4b5563; border-radius: 2px; }
    </style>
</head>
<body class="text-gray-100 p-4 md:p-6">
    <div class="max-w-7xl mx-auto">
        <!-- Header -->
        <div class="flex items-center justify-between mb-6">
            <h1 class="text-2xl font-bold flex items-center gap-2">
                <span class="text-3xl">⚡</span> Claude Monitor
            </h1>
            <div class="flex items-center gap-3 text-sm">
                <div id="main-status" class="flex items-center gap-2 px-3 py-1.5 bg-gray-800 rounded-full">
                    <span id="status-dot" class="w-2 h-2 rounded-full bg-gray-500"></span>
                    <span id="status-text">Checking...</span>
                </div>
                <span class="text-gray-500 font-mono text-xs" id="last-update"></span>
            </div>
        </div>

        <!-- Today's Usage Banner -->
        <div id="today-banner" class="bg-gradient-to-r from-indigo-900/50 to-purple-900/50 rounded-xl p-4 border border-indigo-700/50 mb-6">
            <div class="flex flex-wrap items-center justify-between gap-4">
                <div>
                    <div class="text-indigo-300 text-xs font-medium mb-1">TODAY'S USAGE</div>
                    <div class="flex items-baseline gap-3">
                        <span id="today-cost" class="text-3xl font-bold text-white">$0.00</span>
                        <span id="today-tokens" class="text-sm text-indigo-300">0 tokens</span>
                    </div>
                </div>
                <div class="flex gap-6 text-sm">
                    <div class="text-center">
                        <div class="text-indigo-400 text-xs">Messages</div>
                        <div id="today-messages" class="text-xl font-semibold text-white">0</div>
                    </div>
                    <div class="text-center">
                        <div class="text-indigo-400 text-xs">Sessions</div>
                        <div id="today-sessions" class="text-xl font-semibold text-white">0</div>
                    </div>
                    <div class="text-center border-l border-indigo-700 pl-6">
                        <div class="text-indigo-400 text-xs">Projected Monthly</div>
                        <div id="projected-monthly" class="text-xl font-semibold text-amber-400">$0</div>
                    </div>
                </div>
            </div>
        </div>

        <!-- Usage Rate / Burn Rate -->
        <div class="bg-gradient-to-r from-gray-800/50 to-gray-900/50 rounded-xl p-4 border border-gray-700/50 mb-6">
            <div class="flex flex-wrap items-center justify-between gap-4">
                <div class="flex gap-6">
                    <div>
                        <div class="text-gray-500 text-xs mb-1">Daily Average</div>
                        <div id="rate-daily" class="text-lg font-semibold text-cyan-400">-</div>
                    </div>
                    <div>
                        <div class="text-gray-500 text-xs mb-1">This Week</div>
                        <div id="rate-weekly" class="text-lg font-semibold text-blue-400">-</div>
                    </div>
                    <div>
                        <div class="text-gray-500 text-xs mb-1">Today's Rate</div>
                        <div id="rate-today-hourly" class="text-lg font-semibold text-purple-400">-</div>
                    </div>
                </div>
                <div class="flex gap-6 border-l border-gray-700 pl-6">
                    <div>
                        <div class="text-gray-500 text-xs mb-1">Est. Weekly Cost</div>
                        <div id="est-weekly" class="text-lg font-semibold text-amber-400">-</div>
                    </div>
                    <div>
                        <div class="text-gray-500 text-xs mb-1">Days Tracked</div>
                        <div id="days-tracked" class="text-lg font-semibold text-gray-300">-</div>
                    </div>
                </div>
            </div>
        </div>

        <!-- Summary Stats Row -->
        <div class="grid grid-cols-3 md:grid-cols-6 gap-3 mb-6">
            <div class="bg-gray-800/50 rounded-lg p-3 border border-gray-700/50">
                <div class="text-gray-500 text-xs">Active Now</div>
                <div class="flex items-baseline gap-2">
                    <span id="stat-active" class="text-2xl font-bold text-green-400">-</span>
                    <span id="stat-waiting-badge" class="text-xs text-yellow-400 hidden"></span>
                </div>
            </div>
            <div class="bg-gray-800/50 rounded-lg p-3 border border-gray-700/50">
                <div class="text-gray-500 text-xs">All-time Sessions</div>
                <div id="stat-total" class="text-2xl font-bold text-blue-400">-</div>
            </div>
            <div class="bg-gray-800/50 rounded-lg p-3 border border-gray-700/50">
                <div class="text-gray-500 text-xs">Total Messages</div>
                <div id="stat-messages" class="text-2xl font-bold text-purple-400">-</div>
            </div>
            <div class="bg-gray-800/50 rounded-lg p-3 border border-gray-700/50">
                <div class="text-gray-500 text-xs">Total Tokens</div>
                <div id="stat-tokens" class="text-2xl font-bold text-cyan-400">-</div>
            </div>
            <div class="bg-gray-800/50 rounded-lg p-3 border border-emerald-700/50 bg-emerald-900/20">
                <div class="text-gray-500 text-xs">Total Cost</div>
                <div id="stat-cost" class="text-2xl font-bold text-emerald-400">-</div>
            </div>
            <div class="bg-gray-800/50 rounded-lg p-3 border border-gray-700/50">
                <div class="text-gray-500 text-xs">Avg/Message</div>
                <div id="stat-avg-msg" class="text-2xl font-bold text-orange-400">-</div>
            </div>
        </div>

        <!-- Active Sessions -->
        <div class="bg-gray-800/50 rounded-xl p-4 border border-gray-700/50 mb-6">
            <div class="flex items-center justify-between mb-3">
                <h2 class="text-lg font-semibold flex items-center gap-2">
                    <span class="pulse w-2 h-2 rounded-full bg-green-500"></span>
                    Active Sessions
                </h2>
                <div id="active-session-cost" class="text-sm text-emerald-400 font-medium"></div>
            </div>
            <div id="active-list" class="space-y-2">
                <div class="text-gray-500 text-sm py-4 text-center">No active sessions</div>
            </div>
        </div>

        <!-- Charts Row -->
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-6">
            <div class="bg-gray-800/50 rounded-xl p-4 border border-gray-700/50">
                <h2 class="text-sm font-medium text-gray-400 mb-3">Daily Cost (Last 14 Days)</h2>
                <canvas id="costChart" height="160"></canvas>
            </div>
            <div class="bg-gray-800/50 rounded-xl p-4 border border-gray-700/50">
                <h2 class="text-sm font-medium text-gray-400 mb-3">Model Usage & Cost</h2>
                <div id="model-usage" class="space-y-1">
                    <div class="text-gray-500 text-sm">Loading...</div>
                </div>
            </div>
        </div>

        <!-- Hourly Activity -->
        <div class="bg-gray-800/50 rounded-xl p-4 border border-gray-700/50 mb-6">
            <h2 class="text-sm font-medium text-gray-400 mb-3">Activity by Hour (All Time)</h2>
            <div id="hourly-activity" class="flex gap-1 items-end h-16">
                <div class="text-gray-500 text-sm">Loading...</div>
            </div>
            <div class="flex justify-between text-xs text-gray-600 mt-1">
                <span>12am</span><span>6am</span><span>12pm</span><span>6pm</span><span>11pm</span>
            </div>
        </div>

        <!-- Daily Usage Table -->
        <div class="bg-gray-800/50 rounded-xl p-4 border border-gray-700/50 mb-6">
            <h2 class="text-sm font-medium text-gray-400 mb-3">Daily Usage History</h2>
            <div class="overflow-x-auto scrollbar-thin">
                <table class="w-full text-sm">
                    <thead>
                        <tr class="text-gray-500 text-xs border-b border-gray-700">
                            <th class="text-left py-2 px-2">Date</th>
                            <th class="text-right py-2 px-2">Tokens</th>
                            <th class="text-right py-2 px-2">Cost</th>
                            <th class="text-right py-2 px-2">Messages</th>
                            <th class="text-right py-2 px-2">Sessions</th>
                            <th class="text-left py-2 px-2">Models</th>
                        </tr>
                    </thead>
                    <tbody id="daily-table" class="text-gray-300">
                        <tr><td colspan="6" class="text-center py-4 text-gray-500">Loading...</td></tr>
                    </tbody>
                </table>
            </div>
        </div>

        <!-- Recent Sessions -->
        <div class="bg-gray-800/30 rounded-xl p-4 border border-gray-700/30">
            <h2 class="text-sm font-medium text-gray-500 mb-3">Recent (24h)</h2>
            <div id="recent-list" class="flex flex-wrap gap-2">
                <span class="text-gray-600 text-sm">Loading...</span>
            </div>
        </div>

        <!-- Footer -->
        <div class="mt-6 text-center text-xs text-gray-600">
            <span id="first-session"></span>
        </div>
    </div>

    <script>
        let costChart = null;
        let lastData = null;
        const fmt = n => n >= 1e6 ? (n/1e6).toFixed(1)+'M' : n >= 1e3 ? (n/1e3).toFixed(1)+'K' : String(n);
        const fmtCost = c => c >= 1 ? '$' + c.toFixed(2) : '$' + c.toFixed(4);

        function statusBadge(status) {
            if (status === 'waiting_input') return '<span class="px-2 py-0.5 bg-yellow-500/20 text-yellow-400 text-xs rounded-full animate-pulse">⏳ waiting</span>';
            if (status === 'working') return '<span class="px-2 py-0.5 bg-green-500/20 text-green-400 text-xs rounded-full">⚡ working</span>';
            return '<span class="px-2 py-0.5 bg-gray-500/20 text-gray-400 text-xs rounded-full">idle</span>';
        }

        function modelName(m) {
            return m.replace('claude-', '').replace('-20251101', '').replace('-20250929', '').replace('-thinking', ' (think)').replace('gemini-', '').replace('-high', '');
        }

        function flash(el) {
            el.style.transition = 'none';
            el.style.opacity = '0.5';
            setTimeout(() => { el.style.transition = 'opacity 0.3s'; el.style.opacity = '1'; }, 50);
        }

        function update() {
            fetch('/api/stats').then(r => r.json()).then(data => {
                // Status
                const dot = document.getElementById('status-dot');
                const txt = document.getElementById('status-text');
                if (data.summary.waiting_input > 0) {
                    dot.className = 'w-2 h-2 rounded-full bg-yellow-500 pulse';
                    txt.textContent = 'Waiting Input';
                    txt.className = 'text-yellow-400';
                } else if (data.summary.active_count > 0) {
                    dot.className = 'w-2 h-2 rounded-full bg-green-500 pulse';
                    txt.textContent = 'Running';
                    txt.className = 'text-green-400';
                } else {
                    dot.className = 'w-2 h-2 rounded-full bg-gray-500';
                    txt.textContent = 'Idle';
                    txt.className = 'text-gray-400';
                }

                // Today's usage
                const today = data.today_usage;
                if (today) {
                    document.getElementById('today-cost').textContent = fmtCost(today.cost);
                    document.getElementById('today-tokens').textContent = fmt(today.tokens) + ' tokens';
                    document.getElementById('today-messages').textContent = today.messages;
                    document.getElementById('today-sessions').textContent = today.sessions;
                } else {
                    document.getElementById('today-cost').textContent = '$0.00';
                    document.getElementById('today-tokens').textContent = '0 tokens';
                    document.getElementById('today-messages').textContent = '0';
                    document.getElementById('today-sessions').textContent = '0';
                }

                // Stats
                document.getElementById('stat-active').textContent = data.summary.active_count;
                const waitBadge = document.getElementById('stat-waiting-badge');
                if (data.summary.waiting_input > 0) {
                    waitBadge.textContent = '(' + data.summary.waiting_input + ' waiting)';
                    waitBadge.classList.remove('hidden');
                } else {
                    waitBadge.classList.add('hidden');
                }
                document.getElementById('stat-total').textContent = data.summary.total_sessions;
                document.getElementById('stat-messages').textContent = fmt(data.summary.total_messages);
                document.getElementById('stat-tokens').textContent = fmt(data.summary.total_tokens);
                document.getElementById('stat-cost').textContent = '$' + data.summary.total_cost.toFixed(2);
                document.getElementById('stat-avg-msg').textContent = fmtCost(data.summary.avg_cost_per_message);
                document.getElementById('projected-monthly').textContent = '$' + data.summary.projected_monthly.toFixed(0);

                // Usage rates
                document.getElementById('rate-daily').textContent = '$' + data.summary.daily_avg_cost.toFixed(2) + '/day';
                document.getElementById('rate-weekly').textContent = '$' + data.summary.weekly_cost.toFixed(2);
                document.getElementById('rate-today-hourly').textContent = '$' + data.summary.today_hourly_rate.toFixed(2) + '/hr';
                document.getElementById('est-weekly').textContent = '$' + data.summary.est_weekly.toFixed(0);
                document.getElementById('days-tracked').textContent = data.summary.days_active;

                const now = new Date();
                document.getElementById('last-update').textContent = now.toLocaleTimeString() + '.' + String(now.getMilliseconds()).padStart(3,'0').slice(0,1);

                // First session date
                if (data.summary.first_session) {
                    const firstDate = new Date(data.summary.first_session).toLocaleDateString();
                    document.getElementById('first-session').textContent = 'Tracking since ' + firstDate;
                }

                // Active session cost
                if (data.summary.active_sessions_cost > 0) {
                    document.getElementById('active-session-cost').textContent = 'Session cost: ' + fmtCost(data.summary.active_sessions_cost) + ' (' + fmt(data.summary.active_sessions_tokens) + ' tokens)';
                } else {
                    document.getElementById('active-session-cost').textContent = '';
                }

                // Active sessions
                const activeEl = document.getElementById('active-list');
                const activeChanged = JSON.stringify(data.active_sessions) !== JSON.stringify(lastData?.active_sessions);
                if (activeChanged) flash(activeEl);

                if (data.active_sessions.length === 0) {
                    activeEl.innerHTML = '<div class="text-gray-500 text-sm py-4 text-center">No active sessions</div>';
                } else {
                    activeEl.innerHTML = data.active_sessions.map(s => {
                        const sesTokens = s.tokens ? (s.tokens.input_tokens + s.tokens.output_tokens + s.tokens.cache_read + s.tokens.cache_write) : 0;
                        const sesCost = s.cost || 0;
                        return `
                        <div class="bg-gray-900/50 rounded-lg p-3 border-2 ${s.status === 'waiting_input' ? 'border-yellow-500/60 bg-yellow-500/5' : 'border-gray-700/50'}">
                            <div class="flex items-center justify-between mb-2">
                                <div class="flex items-center gap-2">
                                    <span class="font-medium text-white">${s.project_short}</span>
                                    ${statusBadge(s.status)}
                                    ${s.model ? `<span class="text-xs text-gray-500">${modelName(s.model)}</span>` : ''}
                                </div>
                                <div class="flex items-center gap-3">
                                    <span class="text-xs text-emerald-400 font-medium">${fmtCost(sesCost)}</span>
                                    <span class="text-xs text-gray-500">${s.last_modified}</span>
                                </div>
                            </div>
                            ${s.status === 'waiting_input' && s.waiting_reason ? `<div class="text-xs text-yellow-400 mb-2 font-medium">⚠️ ${s.waiting_reason}</div>` : ''}
                            ${s.current_activity ? `<div class="text-sm ${s.status === 'waiting_input' ? 'text-yellow-300' : 'text-blue-400'} mb-1">${s.current_activity}</div>` : ''}
                            ${s.subagent_detail ? `<div class="text-xs text-purple-400 mb-2 pl-3 border-l-2 border-purple-500/50 bg-purple-500/5 py-1 rounded-r">${s.subagent_detail}</div>` : ''}
                            <div class="flex items-center justify-between mt-2">
                                ${s.last_user_message ? `<div class="text-xs text-gray-500 truncate flex-1">You: "${s.last_user_message}"</div>` : '<div></div>'}
                                <div class="text-xs text-gray-600 flex gap-2 ml-2">
                                    <span>${fmt(sesTokens)} tok</span>
                                    <span>${s.tokens?.messages || 0} msg</span>
                                </div>
                            </div>
                        </div>
                    `}).join('');
                }

                // Recent sessions
                const recentEl = document.getElementById('recent-list');
                if (data.recent_sessions.length === 0) {
                    recentEl.innerHTML = '<span class="text-gray-600 text-sm">None</span>';
                } else {
                    recentEl.innerHTML = data.recent_sessions.map(s =>
                        `<span class="px-2 py-1 bg-gray-700/30 rounded text-xs text-gray-400">${s.project_short} <span class="text-gray-600">${s.last_modified}</span></span>`
                    ).join('');
                }

                // Model usage (combined historical + today)
                const modelEl = document.getElementById('model-usage');
                const usage = data.model_usage || {};
                const costs = data.model_costs || {};
                if (Object.keys(usage).length === 0) {
                    modelEl.innerHTML = '<div class="text-gray-500 text-sm">No data</div>';
                } else {
                    const getTotal = m => (m.inputTokens||0) + (m.outputTokens||0) + (m.cacheReadInputTokens||0) + (m.cacheCreationInputTokens||0);
                    const totalCost = Object.values(costs).reduce((s, c) => s + c, 0);
                    const sorted = Object.entries(usage).sort((a,b) => (costs[b[0]]||0) - (costs[a[0]]||0));

                    modelEl.innerHTML = sorted.map(([model, s]) => {
                        const tokens = getTotal(s);
                        const cost = costs[model] || 0;
                        const pct = totalCost > 0 ? (cost/totalCost*100) : 0;
                        const inOut = (s.inputTokens||0) + (s.outputTokens||0);
                        const cache = (s.cacheReadInputTokens||0) + (s.cacheCreationInputTokens||0);
                        return `
                            <div class="py-2 border-b border-gray-700/30 last:border-0">
                                <div class="flex justify-between items-center text-xs mb-1 gap-2">
                                    <span class="text-gray-300 font-medium truncate">${modelName(model)}</span>
                                    <span class="text-emerald-400 font-medium whitespace-nowrap">${fmtCost(cost)}</span>
                                </div>
                                <div class="h-1.5 bg-gray-700 rounded-full overflow-hidden mb-1">
                                    <div class="h-full bg-gradient-to-r from-emerald-500 to-cyan-500" style="width:${pct}%"></div>
                                </div>
                                <div class="flex gap-2 text-xs text-gray-500">
                                    <span>${fmt(tokens)} tok</span>
                                    <span>in/out: ${fmt(inOut)}</span>
                                    <span>cache: ${fmt(cache)}</span>
                                </div>
                            </div>
                        `;
                    }).join('');
                }

                // Daily usage table
                const dailyTable = document.getElementById('daily-table');
                const dailyUsage = (data.daily_usage || []).slice().reverse();
                if (dailyUsage.length === 0) {
                    dailyTable.innerHTML = '<tr><td colspan="6" class="text-center py-4 text-gray-500">No data</td></tr>';
                } else {
                    dailyTable.innerHTML = dailyUsage.map(d => `
                        <tr class="border-b border-gray-700/30 hover:bg-gray-700/20">
                            <td class="py-2 px-2 font-medium">${d.date}</td>
                            <td class="py-2 px-2 text-right text-cyan-400">${fmt(d.tokens)}</td>
                            <td class="py-2 px-2 text-right text-emerald-400">${fmtCost(d.cost)}</td>
                            <td class="py-2 px-2 text-right">${d.messages}</td>
                            <td class="py-2 px-2 text-right">${d.sessions}</td>
                            <td class="py-2 px-2 text-gray-500 text-xs">${d.models.map(modelName).join(', ')}</td>
                        </tr>
                    `).join('');
                }

                // Hourly activity heatmap
                const hourlyEl = document.getElementById('hourly-activity');
                const hourCounts = data.hour_counts || {};
                const maxHour = Math.max(...Object.values(hourCounts), 1);
                let hourBars = '';
                for (let h = 0; h < 24; h++) {
                    const count = hourCounts[String(h)] || 0;
                    const pct = (count / maxHour) * 100;
                    const color = count === 0 ? 'bg-gray-700' : pct > 60 ? 'bg-emerald-500' : pct > 30 ? 'bg-emerald-600' : 'bg-emerald-700';
                    hourBars += `<div class="flex-1 ${color} rounded-t" style="height:${Math.max(4, pct)}%" title="${h}:00 - ${count} sessions"></div>`;
                }
                hourlyEl.innerHTML = hourBars || '<div class="text-gray-500 text-sm">No data</div>';

                // Cost chart
                const dailyForChart = data.daily_usage || [];
                if (costChart) {
                    costChart.data.labels = dailyForChart.map(d => d.date.slice(5));
                    costChart.data.datasets[0].data = dailyForChart.map(d => d.cost);
                    costChart.update();
                } else if (dailyForChart.length > 0) {
                    costChart = new Chart(document.getElementById('costChart'), {
                        type: 'bar',
                        data: {
                            labels: dailyForChart.map(d => d.date.slice(5)),
                            datasets: [
                                { label: 'Cost ($)', data: dailyForChart.map(d => d.cost), backgroundColor: 'rgba(16, 185, 129, 0.6)', borderColor: '#10b981', borderWidth: 1 }
                            ]
                        },
                        options: {
                            responsive: true,
                            plugins: { legend: { display: false } },
                            scales: {
                                x: { grid: { color: '#1f2937' }, ticks: { color: '#6b7280' } },
                                y: { grid: { color: '#1f2937' }, ticks: { color: '#6b7280', callback: v => '$' + v } }
                            }
                        }
                    });
                }
                lastData = data;
            }).catch(e => console.error(e));
        }

        update();
        setInterval(update, 1000);
    </script>
</body>
</html>
"""


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8888)
