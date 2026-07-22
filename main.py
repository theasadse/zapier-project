import os
from dotenv import load_dotenv

# Langchain and Zapier imports
from langchain_community.agent_toolkits import ZapierToolkit
from langchain_community.utilities.zapier import ZapierNLAWrapper
from langchain_google_genai import ChatGoogleGenerativeAI

# LangGraph imports
from langgraph.prebuilt import create_react_agent
from langchain_core.messages import HumanMessage

# Load environment variables (API keys)
load_dotenv()

def get_zapier_tools():
    """
    Initializes the Zapier NLA wrapper and returns the available tools
    based on the actions exposed in your Zapier account.
    """
    zapier_api_key = os.getenv("ZAPIER_NLA_API_KEY")
    if not zapier_api_key:
        raise ValueError("ZAPIER_NLA_API_KEY not found in environment variables.")

    # Initialize Zapier Wrapper
    zapier = ZapierNLAWrapper()
    
    # Create the toolkit using the wrapper
    toolkit = ZapierToolkit.from_zapier_nla_wrapper(zapier)
    
    # Return the tools
    return toolkit.get_tools()

def main():
    print("Welcome to the LangGraph + Zapier Google Calendar Creator App!")
    print("Initializing...")

    try:
        # 1. Initialize Tools
        tools = get_zapier_tools()
        print(f"Successfully loaded {len(tools)} tool(s) from Zapier NLA.")
        for t in tools:
            print(f" - {t.name}: {t.description}")
            
        # 2. Initialize LLM
        # Using Gemini model which supports tool calling
        llm = ChatGoogleGenerativeAI(model="gemini-1.5-flash", temperature=0)

        # 3. Create the LangGraph ReAct Agent
        # The prebuilt create_react_agent handles the state management (messages) and tool execution
        agent_executor = create_react_agent(llm, tools)
        
        print("\nAgent initialized! You can now type your prompt.")
        print("Example: 'Schedule a meeting with John for tomorrow at 3 PM'")
        print("Type 'exit' or 'quit' to stop.\n")

        # 4. Interactive Loop
        while True:
            user_input = input("Prompt > ")
            if user_input.lower() in ["exit", "quit"]:
                break
                
            if not user_input.strip():
                continue
                
            print("\nThinking...")
            # We pass the user message into the graph
            inputs = {"messages": [HumanMessage(content=user_input)]}
            
            # Stream the events from the graph
            for event in agent_executor.stream(inputs, stream_mode="values"):
                # `event["messages"]` contains the updated list of messages.
                # The last message is usually the most recent one.
                message = event["messages"][-1]
                message.pretty_print()
            
            print("\n------------------------------------------------------------\n")

    except Exception as e:
        print(f"\nAn error occurred: {e}")
        print("Please ensure your API keys are correct and you have set up Zapier NLA actions.")

if __name__ == "__main__":
    main()
