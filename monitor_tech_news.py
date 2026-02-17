
import os
import sys
import json
import subprocess
from datetime import datetime, timedelta

# Ensure we're in the ringshot directory for subprocess calls
ringshot_dir = os.path.dirname(os.path.abspath(__file__))
os.chdir(ringshot_dir)

# Helper to run shell commands and capture output
def run_command(command):
    try:
        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            check=True
        )
        return result.stdout.strip()
    except subprocess.CalledProcessError as e:
        print(f"Error executing command: {command}")
        print(f"STDOUT: {e.stdout}")
        print(f"STDERR: {e.stderr}")
        return None
    except Exception as e:
        print(f"An unexpected error occurred: {e}")
        return None

def get_latest_tech_news():
    print("Searching for latest AI and tech news...")
    # Search for news from the last 30 minutes
    now = datetime.now()
    thirty_minutes_ago = now - timedelta(minutes=30)
    freshness_filter = f"{thirty_minutes_ago.strftime('%Y-%m-%dT%H:%M:%S')}Zto{now.strftime('%Y-%m-%dT%H:%M:%S')}Z"

    # Using the web_search tool via OpenClaw's exec
    search_command = f"openclaw web_search --query 'latest AI and tech news' --count 5 --freshness '{freshness_filter}' --ui_lang 'en' --search_lang 'en'"
    
    # This won't work directly as web_search is not a shell command, but an OpenClaw tool.
    # The agent itself calls web_search. I need to simulate how the agent would call it.
    # For a cron job, this script will need to communicate back to the agent.
    # For now, I'll simulate a direct call for testing.
    # This will require the script to be run by the OpenClaw agent itself, or for the script to use the OpenClaw SDK.
    # Since this script will be executed *by* the cron job, it won't have direct access to the web_search tool.
    # I need to re-think this. The cron job's payload needs to be an agentTurn or systemEvent.
    # I cannot call openclaw web_search directly from this script unless it's running *as* the agent.

    # Re-evaluating: The cron job will trigger an `agentTurn` with a message that I, the agent,
    # will then process. This script is therefore not meant to be run directly by cron,
    # but rather as a helper or logic within a larger agent turn.

    # Let's adjust the plan. The cron job will trigger an agentTurn. The agent will then
    # use its web_search tool and then use sms.py. This script will only be for the "notability"
    # and "summarization" logic.

    # For now, I'll just return a placeholder. The actual web search will be done by the agent.
    return [
        {"title": "Placeholder News 1", "snippet": "A test for the monitoring system."},
        {"title": "Placeholder News 2", "snippet": "Another test to ensure functionality."}
    ]

def determine_notability(news_items):
    notable_news = []
    keywords = ["breakthrough", "new model", "game-changing", "significant advance", "major announcement"]
    for item in news_items:
        title = item.get("title", "").lower()
        snippet = item.get("snippet", "").lower()
        
        is_notable = False
        for keyword in keywords:
            if keyword in title or keyword in snippet:
                is_notable = True
                break
        
        if is_notable:
            # Placeholder for actual summarization and leverage points by the LLM
            # For now, I'll just append the item with a generic explanation
            item["notability_reason"] = "Contains keywords indicating a significant development."
            item["leverage_points"] = "Consider how this might impact current AI applications or development workflows."
            notable_news.append(item)
    return notable_news

def send_sms_update(to_number, message):
    print(f"Sending SMS to {to_number}: {message[:50]}...")
    sms_command = f"python3.13 sms.py '{to_number}' -m '{message}'"
    result = run_command(sms_command)
    if result:
        print(f"SMS result: {result}")
    else:
        print("Failed to send SMS.")

def main():
    MY_PHONE_NUMBER = os.getenv("OWNER_PHONE_NUMBER", "+16479206300") # Use the owner's phone number from env

    news_items = get_latest_tech_news() # This will be replaced by agent's web_search results

    if not news_items:
        print("No news items found or web search failed.")
        return

    notable_updates = determine_notability(news_items)

    if not notable_updates:
        print("No notable news found in the latest fetch.")
        return

    # Construct the SMS message
    sms_body = "Latest Tech & AI News Update:\n"
    for update in notable_updates:
        sms_body += f"\n---\nTitle: {update.get('title', 'N/A')}\n"
        sms_body += f"Snippet: {update.get('snippet', 'N/A')}\n"
        sms_body += f"Notable: {update.get('notability_reason', 'N/A')}\n"
        sms_body += f"Leverage: {update.get('leverage_points', 'N/A')}\n"
        # Truncate to fit SMS limits (approx 160 characters per segment, aim for < 480 total for 3 segments)
        if len(sms_body) > 400: # Arbitrary limit for now
            sms_body += "... (truncated)"
            break
    
    send_sms_update(MY_PHONE_NUMBER, sms_body)

if __name__ == "__main__":
    main()
