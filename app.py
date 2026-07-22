import os
import asyncio
import traceback
from flask import Flask, request, jsonify, render_template_string
from dotenv import load_dotenv
import httpx

from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.prebuilt import create_react_agent
from langchain_core.messages import HumanMessage

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from langchain_mcp_adapters.tools import load_mcp_tools

app = Flask(__name__)
load_dotenv()


def find_http_status_error(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return exc

    if isinstance(exc, BaseExceptionGroup):
        for inner_exc in exc.exceptions:
            matched = find_http_status_error(inner_exc)
            if matched is not None:
                return matched

    cause = getattr(exc, "__cause__", None)
    if cause is not None:
        matched = find_http_status_error(cause)
        if matched is not None:
            return matched

    context = getattr(exc, "__context__", None)
    if context is not None:
        matched = find_http_status_error(context)
        if matched is not None:
            return matched

    return None

HTML_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
    <title>Calendar AI Assistant (MCP)</title>
    <style>
        body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; background-color: #f9fafb; margin: 0; padding: 20px; display: flex; justify-content: center; }
        .container { background-color: white; border-radius: 8px; box-shadow: 0 4px 6px rgba(0,0,0,0.1); padding: 24px; max-width: 600px; width: 100%; }
        h1 { color: #111827; font-size: 24px; margin-top: 0; }
        .setup-box { background-color: #f3f4f6; padding: 16px; border-radius: 6px; margin-bottom: 20px; }
        input[type="password"], input[type="text"] { width: 100%; padding: 10px; margin: 8px 0; border: 1px solid #d1d5db; border-radius: 4px; box-sizing: border-box; }
        button { background-color: #3b82f6; color: white; padding: 10px 16px; border: none; border-radius: 4px; cursor: pointer; font-weight: bold; width: 100%; margin-top: 8px; }
        button:hover { background-color: #2563eb; }
        .chat-box { border: 1px solid #e5e7eb; border-radius: 6px; padding: 16px; min-height: 200px; max-height: 400px; overflow-y: auto; margin-bottom: 16px; background: #f9fafb; }
        .message { margin-bottom: 12px; padding: 10px; border-radius: 6px; }
        .user-message { background-color: #e0f2fe; color: #0369a1; text-align: right; margin-left: 20%; }
        .bot-message { background-color: #e5e7eb; color: #1f2937; margin-right: 20%; }
        .loading { font-style: italic; color: #6b7280; display: none; margin-bottom: 10px; }
    </style>
</head>
<body>
    <div class="container">
        <h1>📅 Calendar AI Assistant (MCP)</h1>
        
        <div class="setup-box">
            <h3>Configuration</h3>
            <p style="font-size: 14px; color: #4b5563;">If your keys are in .env, just leave these blank.</p>
            <input type="password" id="google_key" placeholder="Google Gemini API Key" value="{{ google_key }}">
            <input type="password" id="zapier_mcp_url" placeholder="Zapier MCP Server URL" value="{{ zapier_mcp_url }}">
            <input type="password" id="zapier_mcp_secret" placeholder="Zapier MCP Secret" value="{{ zapier_mcp_secret }}">
        </div>

        <div class="chat-box" id="chat_box">
            <div class="message bot-message">Hello! Tell me what to schedule on your calendar. I am now using Zapier's fast MCP protocol!</div>
        </div>
        
        <div class="loading" id="loading">Thinking and talking to Zapier...</div>
        
        <input type="text" id="prompt" placeholder="E.g. Schedule a meeting with John tomorrow at 3pm" onkeypress="if(event.key === 'Enter') sendPrompt()">
        <button onclick="sendPrompt()">Send Request</button>
    </div>

    <script>
        function sendPrompt() {
            const promptEl = document.getElementById('prompt');
            const chatBox = document.getElementById('chat_box');
            const loading = document.getElementById('loading');
            const promptText = promptEl.value;
            
            if (!promptText) return;

            // Add user message to UI
            chatBox.innerHTML += `<div class="message user-message">${promptText}</div>`;
            promptEl.value = '';
            chatBox.scrollTop = chatBox.scrollHeight;
            loading.style.display = 'block';

            // Gather keys
            const gKey = document.getElementById('google_key').value;
            const zUrl = document.getElementById('zapier_mcp_url').value;
            const zSecret = document.getElementById('zapier_mcp_secret').value;

            fetch('/chat', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ prompt: promptText, google_key: gKey, zapier_mcp_url: zUrl, zapier_mcp_secret: zSecret })
            })
            .then(response => response.json())
            .then(data => {
                loading.style.display = 'none';
                if(data.error) {
                    chatBox.innerHTML += `<div class="message bot-message" style="background-color: #fee2e2; color: #991b1b;">Error: ${data.error}</div>`;
                } else {
                    chatBox.innerHTML += `<div class="message bot-message">${data.response}</div>`;
                }
                chatBox.scrollTop = chatBox.scrollHeight;
            })
            .catch(err => {
                loading.style.display = 'none';
                chatBox.innerHTML += `<div class="message bot-message" style="background-color: #fee2e2; color: #991b1b;">Connection Error: ${err}</div>`;
            });
        }
    </script>
</body>
</html>
"""

@app.route("/")
def index():
    return render_template_string(
        HTML_TEMPLATE, 
        google_key=os.getenv("GOOGLE_API_KEY", ""),
        zapier_mcp_url=os.getenv("ZAPIER_MCP_SERVER_URL", ""),
        zapier_mcp_secret=os.getenv("ZAPIER_MCP_SECRET", "")
    )

@app.route("/chat", methods=["POST"])
async def chat():
    data = request.json
    prompt = data.get("prompt")
    
    g_key = (data.get("google_key") or os.getenv("GOOGLE_API_KEY") or "").strip()
    z_url = (data.get("zapier_mcp_url") or os.getenv("ZAPIER_MCP_SERVER_URL") or "").strip()
    z_secret = (data.get("zapier_mcp_secret") or os.getenv("ZAPIER_MCP_SECRET") or "").strip()

    if not g_key or not z_url or not z_secret:
        return jsonify({"error": "Missing API Keys or URL. Please provide them in the UI or .env file."}), 400

    os.environ["GOOGLE_API_KEY"] = g_key

    try:
        # Connect to Zapier MCP Server using HTTP SSE
        async with streamablehttp_client(z_url, headers={"Authorization": f"Bearer {z_secret}"}) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                
                # Load MCP tools as standard LangChain tools
                tools = await load_mcp_tools(session)
                
                # Initialize Gemini and create agent
                llm = ChatGoogleGenerativeAI(model="gemini-2.0-flash", temperature=0)
                agent = create_react_agent(llm, tools)
                
                # Execute agent on prompt
                inputs = {"messages": [HumanMessage(content=prompt)]}
                
                final_message = ""
                async for event in agent.astream(inputs, stream_mode="values"):
                    msg = event["messages"][-1]
                    if msg.content:
                        final_message = msg.content
                        
                return jsonify({"response": final_message})
    except BaseExceptionGroup as e:
        http_error = find_http_status_error(e)
        if http_error is not None and http_error.response is not None and http_error.response.status_code == 401:
            return jsonify({
                "error": "Zapier rejected the MCP credentials with 401 Unauthorized. Check the MCP server URL and regenerate/paste the Zapier MCP secret again."
            }), 401
        traceback.print_exc()
        return jsonify({"error": f"{type(e).__name__}: {str(e)}"}), 400
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": f"{type(e).__name__}: {str(e)}"}), 400

if __name__ == "__main__":
    app.run(port=8501, debug=False)
