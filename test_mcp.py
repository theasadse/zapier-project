import os
import asyncio
from dotenv import load_dotenv

from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.prebuilt import create_react_agent
from langchain_core.messages import HumanMessage

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from langchain_mcp_adapters.tools import load_mcp_tools

load_dotenv()

async def run_prompt(prompt: str):
    g_key = os.getenv("GOOGLE_API_KEY")
    z_url = os.getenv("ZAPIER_MCP_SERVER_URL")
    z_secret = os.getenv("ZAPIER_MCP_SECRET")

    print(f"Connecting to Zapier MCP at: {z_url}")
    
    try:
        async with streamablehttp_client(z_url, headers={"Authorization": f"Bearer {z_secret}"}) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                
                print("Connected! Fetching tools...")
                tools = await load_mcp_tools(session)
                print(f"Fetched {len(tools)} tools: {[t.name for t in tools]}")
                
                llm = ChatGoogleGenerativeAI(model="gemini-2.0-flash", temperature=0)
                agent = create_react_agent(llm, tools)
                
                print(f"\nRunning Prompt: '{prompt}'\n")
                inputs = {"messages": [HumanMessage(content=prompt)]}
                
                async for event in agent.astream(inputs, stream_mode="values"):
                    msg = event["messages"][-1]
                    if msg.content:
                        print(f"Agent: {msg.content}")
                        
    except Exception as e:
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    import sys
    test_prompt = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else "What tools are available?"
    asyncio.run(run_prompt(test_prompt))
