import os
from dotenv import load_dotenv
from google import genai

load_dotenv()

def list_models():
    client = genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))
    try:
        models = client.models.list()
        print("Available Models:")
        for m in models:
            if "gemini" in m.name.lower():
                print(m.name)
    except Exception as e:
        print("Error:", e)

if __name__ == "__main__":
    list_models()
