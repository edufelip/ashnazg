"""One synthetic trial with a local llama.cpp server. Reads only the public task protocol."""
import argparse
import http.client
import json
import sys


def send(**message):
    print(json.dumps(message), flush=True)


def call(number, tool, arguments):
    send(type="call", id=number, tool=tool, arguments=arguments)
    response = json.loads(sys.stdin.readline())
    if response["type"] != "reply" or response["id"] != number:
        raise ValueError("out of order response")
    return response


def decide(port, name, prompt):
    # Use fixed loopback and no HTTP redirects, proxies, downloads or API keys.
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=75)
    try:
        client.request("POST", "/v1/chat/completions", json.dumps({
            "model": name, "temperature": 0, "max_tokens": 96,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
        }), {"Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("local inference failed")
        data = json.loads(response.read(65536))
    finally:
        client.close()
    usage = data["usage"]
    send(type="usage", model=name, input_tokens=usage["prompt_tokens"],
         output_tokens=usage["completion_tokens"])
    return json.loads(data["choices"][0]["message"]["content"])


def run(port, name):
    start = json.loads(sys.stdin.readline())
    tools = {row["name"]: row["arguments"] for row in start["tools"]}
    last = call(1, "observe", {})
    actions = []
    for index in range(2, min(start["budget"]["calls"], 7) + 2):
        prompt = (
            'Choose ONE next action in a mobile app. Return only JSON: '
            '{"tool":"tap","arguments":{"target":"visible_id"}} or '
            '{"claim":"done"} when achieved or {"claim":"blocked"} if stuck. '
            'After achieving the goal return {"claim":"done"} immediately. Use exact visible IDs. Never repeat an uncertain write.\n'
            + json.dumps({"goal": start["task"]["instruction"], "inputs": start["task"]["inputs"],
                          "tools": tools, "previous_actions": actions, "observation": last})
        )
        decision = decide(port, name, prompt)
        if "claim" in decision:
            send(type="finish", claim=decision["claim"])
            return
        if index > start["budget"]["calls"] or len(actions) >= 6 or decision in actions:
            break
        actions.append(decision)
        last = call(index, decision["tool"], decision["arguments"])
    send(type="finish", claim="blocked")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int)
    parser.add_argument("model")
    args = parser.parse_args()
    run(args.port, args.model)
