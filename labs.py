"""Use synthetic data only. Both labs call live Bedrock outside the application guardrail."""

import argparse, time, boto3
from langchain_aws import ChatBedrockConverse
from langchain.agents import create_agent
from langchain_core.tools import tool
from langchain_core.prompts import ChatPromptTemplate


@tool
def landed_price(unit: int, freight: int, quantity: int) -> int:
    """Calculate freight-inclusive total for a quote."""
    return unit * quantity + freight


question = "100 units at INR 920 each plus INR 2000 freight. What is the total?"


def chains(model):
    llm = ChatBedrockConverse(model=model, region_name=boto3.Session().region_name)
    chain = ChatPromptTemplate.from_template("Answer briefly. {question}") | llm
    print("Fixed chain", chain.invoke({"question": question}).content)
    agent = create_agent(
        llm, tools=[landed_price], system_prompt="Use landed_price before answering."
    )
    result = agent.invoke(
        {"messages": [("user", question)]}, config={"recursion_limit": 8}
    )
    for m in result["messages"]:
        print(m.type, getattr(m, "tool_calls", []), m.content)


def compare(models):
    br = boto3.client("bedrock-runtime")
    for model in models:
        for prompt, expected in [
            (question + " Return digits only.", "94000"),
            (
                "Policy: deadline 14 days. Aster takes 21, Bay takes 10. Return only the eligible name.",
                "Bay",
            ),
        ]:
            start = time.monotonic()
            r = br.converse(
                modelId=model,
                messages=[dict(role="user", content=[dict(text=prompt)])],
                inferenceConfig={"maxTokens": 100},
            )
            answer = r["output"]["message"]["content"][-1]["text"].strip()
            print(
                model,
                round(time.monotonic() - start, 2),
                "seconds",
                r["usage"],
                repr(answer),
                "exact",
                answer == expected,
            )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("lab", choices=["compare", "chains"])
    p.add_argument("models", nargs="+")
    a = p.parse_args()
    if a.lab == "compare":
        compare(a.models)
    else:
        chains(a.models[0])
