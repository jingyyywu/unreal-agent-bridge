from openai import OpenAI
import config
client = OpenAI(base_url="https://openrouter.ai/api/v1", api_key=config.API_KEY)
r = client.chat.completions.create(model=config.MODEL,
                                    messages=[{"role": "user", "content": "say pong"}])
print(r.choices[0].message.content)