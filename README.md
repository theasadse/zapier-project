# Zapier Google Calendar Maker

A small Python app that turns natural-language calendar requests into actions through a Zapier MCP server and Google Gemini.

## What it does

This project provides a Flask web app where you can type a prompt such as:

- "Schedule a meeting with John tomorrow at 3 PM"
- "Create a calendar event for my dentist appointment next Friday"

The app sends the request to a LangGraph agent powered by Google Gemini, which uses tools exposed by a Zapier MCP server to interact with your calendar workflow.

## Features

- Web-based chat interface for scheduling requests
- Integration with Google Gemini via LangChain
- MCP-based tool access through Zapier
- Optional command-line testing script for MCP connectivity

## Project files

- app.py - Flask web app with the chat UI and API endpoint
- main.py - CLI version using Zapier NLA tools
- test_mcp.py - CLI script to test MCP connectivity and tool loading
- list_models.py - Utility to list available Gemini models
- requirements.txt - Python dependencies

## Requirements

- Python 3.10+
- A Google Gemini API key
- A running Zapier MCP server URL
- A Zapier MCP secret/access token

## Installation

1. Clone the repository
2. Create and activate a virtual environment
3. Install dependencies

```bash
python -m venv venv
source venv/bin/activate
# On Windows PowerShell:
# .\venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

## Environment configuration

Copy the example environment file and fill in your credentials:

```bash
cp .env.example .env
```

Then update .env with your values:

```env
GOOGLE_API_KEY=your_google_api_key_here
ZAPIER_MCP_SERVER_URL=your_zapier_mcp_server_url_here
ZAPIER_MCP_SECRET=your_zapier_mcp_secret_here
```

## Running the app

Start the Flask app:

```bash
python app.py
```

Then open your browser at:

```text
http://127.0.0.1:8501/
```

## Testing the MCP connection

You can test the MCP setup from the command line:

```bash
python test_mcp.py "What tools are available?"
```

## Notes

- The app expects the Zapier MCP server to be reachable and authenticated.
- If the credentials are missing, the web app will return an error prompting you to provide them.
- The Gemini model used in the current web app is gemini-2.0-flash.
