import base64
import asyncio
import json
import os
import secrets
import threading
import time
import traceback
from pathlib import Path
from urllib.parse import urlencode, urlparse

import httpx
from flask import Flask, request, jsonify, render_template_string, redirect
from dotenv import load_dotenv

from langchain_google_genai import ChatGoogleGenerativeAI
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp.client.auth.oauth2 import PKCEParameters
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthMetadata, OAuthToken, ProtectedResourceMetadata

app = Flask(__name__)
load_dotenv(override=True)

OAUTH_STATE_PATH = Path(__file__).with_name(".zapier_oauth_state.json")
OAUTH_LOCK = threading.Lock()
PENDING_OAUTH: dict[str, object] = {}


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


def find_quota_error(exc):
    message = str(exc)
    if "RESOURCE_EXHAUSTED" in message or "429" in message or "quota" in message.lower():
        return message

    if exc.__class__.__name__ in {"ClientError", "ChatGoogleGenerativeAIError"}:
        return message

    if isinstance(exc, BaseExceptionGroup):
        for inner_exc in exc.exceptions:
            matched = find_quota_error(inner_exc)
            if matched is not None:
                return matched

    cause = getattr(exc, "__cause__", None)
    if cause is not None:
        matched = find_quota_error(cause)
        if matched is not None:
            return matched

    context = getattr(exc, "__context__", None)
    if context is not None:
        matched = find_quota_error(context)
        if matched is not None:
            return matched

    return None


def load_oauth_payload() -> dict[str, object] | None:
    if not OAUTH_STATE_PATH.exists():
        return None

    with OAUTH_STATE_PATH.open("r", encoding="utf-8") as file_handle:
        return json.load(file_handle)


def save_oauth_payload(payload: dict[str, object]) -> None:
    with OAUTH_STATE_PATH.open("w", encoding="utf-8") as file_handle:
        json.dump(payload, file_handle, indent=2)


def clear_oauth_payload() -> None:
    if OAUTH_STATE_PATH.exists():
        OAUTH_STATE_PATH.unlink()


def get_server_url() -> str:
    return (os.getenv("ZAPIER_MCP_SERVER_URL") or "").strip()


def get_gemini_model_name() -> str:
    return (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()


def build_callback_url() -> str:
    return "http://127.0.0.1:8501/zapier/callback"


def discover_zapier_metadata(server_url: str) -> tuple[ProtectedResourceMetadata, OAuthMetadata]:
    parsed = urlparse(server_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    resource_path = parsed.path.rstrip("/")

    with httpx.Client(timeout=30) as client:
        prm_url = f"{origin}/.well-known/oauth-protected-resource{resource_path}"
        prm_response = client.get(prm_url)
        prm_response.raise_for_status()
        prm = ProtectedResourceMetadata.model_validate_json(prm_response.text)

        auth_server = str(prm.authorization_servers[0])
        oasm_url = f"{auth_server.rstrip('/')}/.well-known/oauth-authorization-server"
        oasm_response = client.get(oasm_url)
        oasm_response.raise_for_status()
        oasm = OAuthMetadata.model_validate_json(oasm_response.text)

        return prm, oasm


def select_scope(prm: ProtectedResourceMetadata, oasm: OAuthMetadata) -> str | None:
    if prm.scopes_supported:
        return " ".join(prm.scopes_supported)
    if oasm.scopes_supported:
        return " ".join(oasm.scopes_supported)
    return None


def register_client(
    server_url: str,
    oasm: OAuthMetadata,
    scope: str | None,
    callback_url: str,
) -> OAuthClientInformationFull:
    client_metadata = OAuthClientMetadata(
        redirect_uris=[callback_url],
        token_endpoint_auth_method="none",
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        scope=scope,
        client_name="Zapier Google Calendar Maker",
    )

    registration_endpoint = str(oasm.registration_endpoint or f"{server_url.rstrip('/')}/register")
    with httpx.Client(timeout=30) as client:
        response = client.post(
            registration_endpoint,
            json=client_metadata.model_dump(by_alias=True, mode="json", exclude_none=True),
            headers={"Content-Type": "application/json"},
        )
        response.raise_for_status()
        return OAuthClientInformationFull.model_validate_json(response.text)


def build_authorization_url(
    oasm: OAuthMetadata,
    client_info: OAuthClientInformationFull,
    prm: ProtectedResourceMetadata,
    scope: str | None,
    callback_url: str,
    state: str,
    code_challenge: str,
) -> str:
    auth_params: dict[str, str] = {
        "response_type": "code",
        "client_id": str(client_info.client_id),
        "redirect_uri": callback_url,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }

    if scope:
        auth_params["scope"] = scope

    if prm.resource:
        auth_params["resource"] = str(prm.resource)

    return f"{str(oasm.authorization_endpoint)}?{urlencode(auth_params)}"


def apply_token_endpoint_auth(
    client_info: OAuthClientInformationFull,
    data: dict[str, str],
    headers: dict[str, str],
) -> tuple[dict[str, str], dict[str, str]]:
    auth_method = client_info.token_endpoint_auth_method or "none"

    if auth_method == "client_secret_basic" and client_info.client_id and client_info.client_secret:
        credentials = f"{client_info.client_id}:{client_info.client_secret}"
        headers["Authorization"] = f"Basic {base64.b64encode(credentials.encode()).decode()}"
        data.pop("client_secret", None)
    elif auth_method == "client_secret_post" and client_info.client_secret:
        data["client_secret"] = client_info.client_secret

    return data, headers


def exchange_code_for_token(
    oasm: OAuthMetadata,
    client_info: OAuthClientInformationFull,
    code: str,
    code_verifier: str,
    callback_url: str,
    prm: ProtectedResourceMetadata,
) -> OAuthToken:
    token_data: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": callback_url,
        "client_id": str(client_info.client_id),
        "code_verifier": code_verifier,
    }

    if prm.resource:
        token_data["resource"] = str(prm.resource)

    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    token_data, headers = apply_token_endpoint_auth(client_info, token_data, headers)

    with httpx.Client(timeout=30) as client:
        response = client.post(str(oasm.token_endpoint), data=token_data, headers=headers)
        response.raise_for_status()
        return OAuthToken.model_validate_json(response.text)


def refresh_access_token(
    payload: dict[str, object],
    callback_url: str,
) -> dict[str, object]:
    token_info = payload.get("token")
    client_info_data = payload.get("client_info")
    oasm_data = payload.get("oauth_metadata")
    prm_data = payload.get("protected_resource_metadata")

    if not isinstance(token_info, dict) or not isinstance(client_info_data, dict) or not isinstance(oasm_data, dict):
        raise ValueError("OAuth payload is incomplete")

    refresh_token = token_info.get("refresh_token")
    if not refresh_token:
        raise ValueError("No refresh token available")

    client_info = OAuthClientInformationFull.model_validate(client_info_data)
    oasm = OAuthMetadata.model_validate(oasm_data)
    prm = ProtectedResourceMetadata.model_validate(prm_data) if isinstance(prm_data, dict) else None

    refresh_data: dict[str, str] = {
        "grant_type": "refresh_token",
        "refresh_token": str(refresh_token),
        "client_id": str(client_info.client_id),
    }

    if prm and prm.resource:
        refresh_data["resource"] = str(prm.resource)

    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    refresh_data, headers = apply_token_endpoint_auth(client_info, refresh_data, headers)

    with httpx.Client(timeout=30) as client:
        response = client.post(str(oasm.token_endpoint), data=refresh_data, headers=headers)
        response.raise_for_status()
        token = OAuthToken.model_validate_json(response.text)

    payload["token"] = token.model_dump(mode="json")
    payload["token_received_at"] = time.time()
    save_oauth_payload(payload)
    return payload


def get_valid_oauth_payload() -> dict[str, object] | None:
    payload = load_oauth_payload()
    if not payload:
        return None

    token_data = payload.get("token")
    if not isinstance(token_data, dict):
        return None

    token = OAuthToken.model_validate(token_data)
    received_at = float(payload.get("token_received_at") or 0)
    expires_in = token.expires_in
    if expires_in is not None and received_at and time.time() > received_at + expires_in - 60:
        try:
            payload = refresh_access_token(payload, build_callback_url())
        except Exception:
            clear_oauth_payload()
            return None

    return payload


def get_access_token() -> str | None:
    payload = get_valid_oauth_payload()
    if not payload:
        return None

    token_data = payload.get("token")
    if not isinstance(token_data, dict):
        return None

    token = OAuthToken.model_validate(token_data)
    return token.access_token

HTML_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
    <title>Calendar AI Assistant (MCP)</title>
    <style>
        body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; background: linear-gradient(180deg, #f8fafc 0%, #eef2ff 100%); margin: 0; padding: 20px; display: flex; justify-content: center; }
        .container { background-color: white; border-radius: 16px; box-shadow: 0 20px 40px rgba(15, 23, 42, 0.08); padding: 24px; max-width: 760px; width: 100%; }
        h1 { color: #0f172a; font-size: 28px; margin-top: 0; margin-bottom: 8px; }
        .setup-box { background: linear-gradient(180deg, #f8fafc 0%, #eef2ff 100%); padding: 16px; border-radius: 12px; margin-bottom: 20px; border: 1px solid #e2e8f0; }
        input[type="password"], input[type="text"] { width: 100%; padding: 10px 12px; margin: 8px 0; border: 1px solid #cbd5e1; border-radius: 10px; box-sizing: border-box; }
        button, .button-link { background-color: #2563eb; color: white; padding: 10px 16px; border: none; border-radius: 10px; cursor: pointer; font-weight: 700; width: 100%; margin-top: 8px; text-align: center; display: inline-block; text-decoration: none; }
        button:hover, .button-link:hover { background-color: #1d4ed8; }
        .secondary-button { background-color: #0f172a; }
        .secondary-button:hover { background-color: #111827; }
        .status { margin: 10px 0 0; font-size: 14px; color: #475569; }
        .status strong { color: #0f172a; }
        .chat-box { border: 1px solid #dbe4f0; border-radius: 12px; padding: 16px; min-height: 220px; max-height: 420px; overflow-y: auto; margin-bottom: 16px; background: #f8fafc; }
        .message { margin-bottom: 12px; padding: 10px; border-radius: 6px; }
        .user-message { background-color: #e0f2fe; color: #0369a1; text-align: right; margin-left: 20%; }
        .bot-message { background-color: #e5e7eb; color: #1f2937; margin-right: 20%; }
        .loading { font-style: italic; color: #6b7280; display: none; margin-bottom: 10px; }
        .config-row { display: grid; grid-template-columns: 1fr auto; gap: 12px; align-items: end; }
    </style>
</head>
<body>
    <div class="container">
        <h1>📅 Calendar AI Assistant (MCP)</h1>
        
        <div class="setup-box">
            <h3>Configuration</h3>
            <p style="font-size: 14px; color: #475569;">Connect Zapier once in the browser. After that, the app will reuse and refresh the OAuth token automatically.</p>
            <input type="password" id="google_key" placeholder="Google Gemini API Key" value="{{ google_key }}">
            <input type="text" id="gemini_model" placeholder="Gemini model" value="{{ gemini_model }}">
            <div class="config-row">
                <input type="text" id="zapier_mcp_url" placeholder="Zapier MCP Server URL" value="{{ zapier_mcp_url }}">
                <a class="button-link secondary-button" href="#" onclick="connectZapier(); return false;">Connect Zapier</a>
            </div>
            <p class="status">Connection status: <strong>{{ connection_status }}</strong></p>
        </div>

        <div class="chat-box" id="chat_box">
            <div class="message bot-message">Hello! Tell me what to schedule on your calendar. I am now using Zapier's fast MCP protocol!</div>
        </div>
        
        <div class="loading" id="loading">Thinking and talking to Zapier...</div>
        
        <input type="text" id="prompt" placeholder="E.g. Schedule a meeting with John tomorrow at 3pm" onkeypress="if(event.key === 'Enter') sendPrompt()">
        <button onclick="sendPrompt()">Send Request</button>
    </div>

    <script>
        function connectZapier() {
            const zUrl = document.getElementById('zapier_mcp_url').value || '';
            const query = zUrl ? `?zapier_mcp_url=${encodeURIComponent(zUrl)}` : '';
            window.location.href = `/zapier/connect${query}`;
        }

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
            const geminiModel = document.getElementById('gemini_model').value;
            const zUrl = document.getElementById('zapier_mcp_url').value;

            fetch('/chat', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ prompt: promptText, google_key: gKey, zapier_mcp_url: zUrl, gemini_model: geminiModel })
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
    payload = get_valid_oauth_payload()
    connection_status = "Connected" if payload and payload.get("token") else "Not connected"
    return render_template_string(
        HTML_TEMPLATE, 
        google_key=os.getenv("GOOGLE_API_KEY", ""),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        zapier_mcp_url=os.getenv("ZAPIER_MCP_SERVER_URL", ""),
        connection_status=connection_status
    )


@app.route("/zapier/connect")
def zapier_connect():
    server_url = (request.args.get("zapier_mcp_url") or get_server_url()).strip()
    if not server_url:
        return jsonify({"error": "Missing Zapier MCP server URL."}), 400

    try:
        prm, oasm = discover_zapier_metadata(server_url)
        callback_url = build_callback_url()
        scope = select_scope(prm, oasm)
        client_info = register_client(server_url, oasm, scope, callback_url)
        pkce = PKCEParameters.generate()
        state = secrets.token_urlsafe(32)

        pending = {
            "server_url": server_url,
            "callback_url": callback_url,
            "protected_resource_metadata": prm.model_dump(mode="json"),
            "oauth_metadata": oasm.model_dump(mode="json"),
            "client_info": client_info.model_dump(mode="json"),
            "scope": scope,
            "code_verifier": pkce.code_verifier,
            "code_challenge": pkce.code_challenge,
            "state": state,
            "created_at": time.time(),
        }

        with OAUTH_LOCK:
            PENDING_OAUTH.clear()
            PENDING_OAUTH.update(pending)

        auth_url = build_authorization_url(oasm, client_info, prm, scope, callback_url, state, pkce.code_challenge)
        return redirect(auth_url)
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": f"Zapier OAuth start failed: {type(e).__name__}: {str(e)}"}), 400


@app.route("/zapier/callback")
def zapier_callback():
    code = request.args.get("code")
    state = request.args.get("state")
    error = request.args.get("error")
    error_description = request.args.get("error_description")

    if error:
        return jsonify({"error": f"Zapier authorization failed: {error}: {error_description or ''}"}), 400

    with OAUTH_LOCK:
        pending = dict(PENDING_OAUTH)

    if not pending:
        return jsonify({"error": "No pending Zapier OAuth session. Start from /zapier/connect."}), 400

    if not code or state != pending.get("state"):
        return jsonify({"error": "Invalid or missing OAuth state."}), 400

    try:
        prm = ProtectedResourceMetadata.model_validate(pending["protected_resource_metadata"])
        oasm = OAuthMetadata.model_validate(pending["oauth_metadata"])
        client_info = OAuthClientInformationFull.model_validate(pending["client_info"])
        callback_url = str(pending["callback_url"])
        code_verifier = str(pending["code_verifier"])

        token = exchange_code_for_token(oasm, client_info, code, code_verifier, callback_url, prm)

        payload = {
            "server_url": pending["server_url"],
            "callback_url": callback_url,
            "protected_resource_metadata": pending["protected_resource_metadata"],
            "oauth_metadata": pending["oauth_metadata"],
            "client_info": pending["client_info"],
            "token": token.model_dump(mode="json"),
            "token_received_at": time.time(),
        }
        save_oauth_payload(payload)

        with OAUTH_LOCK:
            PENDING_OAUTH.clear()

        return """
        <!DOCTYPE html>
        <html>
        <head><title>Zapier Connected</title></head>
        <body style="font-family: sans-serif; padding: 24px;">
            <h2>Zapier connected successfully.</h2>
            <p>You can return to the app and send a calendar request now.</p>
            <p><a href="/">Go back to the app</a></p>
        </body>
        </html>
        """
    except Exception as e:
        traceback.print_exc()
        return jsonify({"error": f"Zapier OAuth callback failed: {type(e).__name__}: {str(e)}"}), 400


@app.route("/zapier/status")
def zapier_status():
    payload = get_valid_oauth_payload()
    return jsonify({"connected": bool(payload and payload.get("token"))})

@app.route("/chat", methods=["POST"])
async def chat():
    data = request.json
    prompt = data.get("prompt")
    
    g_key = (data.get("google_key") or os.getenv("GOOGLE_API_KEY") or "").strip()
    gemini_model = (data.get("gemini_model") or get_gemini_model_name() or "gemini-2.5-flash").strip()
    z_url = (data.get("zapier_mcp_url") or os.getenv("ZAPIER_MCP_SERVER_URL") or "").strip()

    if not g_key or not z_url:
        return jsonify({"error": "Missing Google API key or Zapier MCP server URL. Please provide them in the UI or .env file."}), 400

    access_token = get_access_token()
    if not access_token:
        return jsonify({"error": "Zapier is not connected yet. Click Connect Zapier and finish the browser authorization flow."}), 428

    os.environ["GOOGLE_API_KEY"] = g_key

    try:
        # Connect to Zapier MCP Server using the stored OAuth access token.
        async with streamablehttp_client(z_url, headers={"Authorization": f"Bearer {access_token}"}) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                
                # Load MCP tools as standard LangChain tools
                tools = await load_mcp_tools(session)
                
                # Initialize Gemini and create agent
                print(f"Using Gemini model: {gemini_model}")
                llm = ChatGoogleGenerativeAI(model=gemini_model, temperature=0)
                agent = create_agent(llm, tools=tools)
                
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
                "error": "Zapier rejected the OAuth access token with 401 Unauthorized. Reconnect Zapier from the browser to refresh the authorization flow."
            }), 401

        # The Google client often wraps 429s in nested exception groups.
        quota_error = find_quota_error(e)
        if quota_error is not None:
            return jsonify({
                "error": "Gemini quota exhausted. Enable billing or set GEMINI_MODEL to a model your project can access, then retry.",
                "model": gemini_model,
                "details": quota_error,
            }), 429

        traceback.print_exc()
        return jsonify({"error": f"{type(e).__name__}: {str(e)}"}), 400
    except Exception as e:
        quota_error = find_quota_error(e)
        if quota_error is not None:
            return jsonify({
                "error": "Gemini quota exhausted. Enable billing or set GEMINI_MODEL to a model your project can access, then retry.",
                "model": gemini_model,
                "details": quota_error,
            }), 429

        traceback.print_exc()
        return jsonify({"error": f"{type(e).__name__}: {str(e)}"}), 400

if __name__ == "__main__":
    app.run(port=8501, debug=False)
