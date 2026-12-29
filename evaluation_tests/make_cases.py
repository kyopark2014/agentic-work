"""Write testcases.csv. Prompts are taken or lightly adapted from past task history."""
import csv
from pathlib import Path

WEB = "tavily"
AWS = "aws-document"
SEARCH = "tavily|search"
FETCH = "get_markdown|get_raw_text|get_rendered_html|fetch"
DOCS = "documentation"

# (category, prompt, mcp_servers, skills, expected_tools, expected_keywords)
CASES = [
    ("chat", "안녕", "", "", "", ""),
    ("chat", "휴리스틱이란?", "", "", "", "휴리스틱"),
    ("chat", "원뿔의 중심각을 찾는 공식", "", "", "", "360|2π|2파이"),
    ("chat", "JWT 토큰의 구조와 사용 이유는?", "", "", "", "header|헤더"),
    ("chat", "oauth에서 PKCE에 대해 설명해주세요.", "", "", "", "code_verifier|code verifier"),
    ("chat", "oauth에서 access token, refresh token, id token의 용도와 사용 방법에 대해 설명해주세요.", "", "", "", "refresh"),
    ("chat", "유카타 입는법 알려주세요", "", "", "", "오비|obi|띠"),
    ("chat", "Good restaurants near Gangnam Station?", WEB, "", "", "Gangnam|강남"),
    ("chat", "타미플루는 어떤 약이고 어떤 효과가 있나요?", "", "", "", "인플루엔자|독감"),
    ("weather", "서울 날씨는?", "korea-weather", "", "weather|forecast", "서울"),
    ("weather", "제주 날씨는?", "korea-weather", "", "weather|forecast", "제주"),
    ("weather", "서울과 제주의 날씨 비교해줘", "korea-weather", "", "weather|forecast", "제주"),
    ("weather", "홋카이도 삿포로의 이번주 날씨를 서울과 비교해주세요.", "korea-weather,tavily", "", "weather|forecast|" + SEARCH, "삿포로"),
    ("aws-docs", "AWS Cognito의 OIDC 인증플로우를 설명하세요.", AWS, "", DOCS, "OIDC"),
    ("aws-docs", "aws bedrock의 quota 증설은 어떻게 요청하나요?", AWS, "", DOCS, "Service Quotas|할당량"),
    ("aws-docs", "aws cognito의 Pre Token Generation Lambda 는 어떤 역할을 하나요? 어떻게 설정하나요?", AWS, "", DOCS, "Lambda|람다"),
    ("aws-docs", "aws agentcore websearch 지원 리전은?", AWS, "", DOCS, "us-east-1|리전"),
    ("aws-docs", "Amazon Bedrock AgentCore Runtime V2의 특징과 이전 버전과의 차이는?", AWS, "", DOCS, "V2"),
    ("aws-docs", "AWS AgentCore gateway의 passthrough 옵션의 의미와 동작에 대해 설명하세요.", AWS, "", DOCS, "passthrough|패스스루"),
    ("aws-docs", "AWS의 ECS on EC2와 ECS Managed Instances의 차이점을 비교하세요. 둘다 S3 files를 지원하나요?", AWS, "", DOCS, "Managed Instances"),
    ("aws-docs", "amazon bedrock에서 TPM, RPM은 모델별인가요? 아니면 계정별인가요?", AWS, "", DOCS, "TPM"),
    ("aws-docs", "Amazon Bedrock Data Automation이 한국어를 지원하나요?", AWS, "", DOCS, "한국어"),
    ("aws-docs", "AWS Network Firewall은 어떤 서비스이고 어떻게 비용을 산정하나요?", AWS, "", DOCS, "방화벽|Firewall"),
    ("aws-docs", "aws bedrock으로 모델을 호출할때에 guardrail을 쓰려면 어떻게 하나요? 어떤 api를 써야 하나요?", AWS, "", DOCS, "ApplyGuardrail|Converse|InvokeModel"),
    ("aws-docs", "aws lambda를 생성할때에 runtime source의 AWS-managed runtimes와 Your runtimes는 어떻게 다른가요?", AWS, "", DOCS, "runtime|런타임"),
    ("aws-docs", "agentcore runtime에서 JWT Token으로 인증하도록 하면 oauth 방식으로 인증할수 있나요?", AWS, "", DOCS, "JWT"),
    ("web-search", "aws re:Invent 2026에 새로 나온 서비스는?", WEB, "", SEARCH, "re:Invent"),
    ("web-search", "LG에너지솔루션이 사이버 공격을 받았다고 하는데 국내외로 검색해보세요.", WEB, "", SEARCH, "LG"),
    ("web-search", "amazon의 strands decider에 대해 조사하세요.", WEB, "", SEARCH, "decider|Decider"),
    ("web-search", "langgraph framework에서 근래 4개월간 변경된 주요한 개선사항을 정리하세요", WEB, "", SEARCH + "|" + FETCH, "LangGraph|langgraph"),
    ("web-search", "Kong Gateway는 무엇인가요? LiteLLM과 어떤 차이가 있나요?", WEB, "", "", "LiteLLM"),
    ("web-search", "인천공항 제1터미널 식당에 대해 알아봐줘. 출국심사하고 점심먹으려고함", WEB, "", SEARCH, "터미널"),
    ("web-search", "databricks의 aws와 azure architecture의 형태와 차이점을 알려주세요.", WEB, "", "", "Azure"),
    ("web-search", "claude의 artifact/design 은 어떤 기능인가요?", WEB, "", SEARCH + "|" + FETCH, "artifact|아티팩트"),
    ("url", "https://openai.com/index/animating-worlds/ 정리해줘", WEB, "", FETCH, ""),
    ("url", "https://www.anthropic.com/research/ai-changing-ai-research 정리해줘", WEB, "", FETCH, ""),
    ("url", "https://strandsagents.com/blog/introducing-strands-decider-v2/ 을 정리해주세요.", WEB, "", FETCH, "decider|Decider"),
    ("url", "https://github.com/kyopark2014/ML-Algorithms/blob/main/classification.md 요약해줘", WEB, "", FETCH, "분류|classification"),
    ("url", "https://github.com/kyopark2014/agentic-work/blob/main/skills-over-mcp.md 를 정리하세요", WEB, "", FETCH, "MCP"),
    ("url", "https://claude.com/ko/resources/articles/auto-model-router 정리해주세요", WEB, "", FETCH, "모델|model"),
    ("url", "https://aws.amazon.com/ko/blogs/aws/aws-builds-for-more-ambitious-agents/ 정리하세요", WEB, "", FETCH, "agent|에이전트"),
    ("url", "https://www.marktechpost.com/2026/12/28/what-is-a-decision-model/?amp=1 정리하세요", WEB, "", FETCH, "decision|결정"),
    ("url", "https://mashable.com/tech/tech-trends-to-expect-ces-2027 정리하세요", WEB, "", FETCH, "CES"),
    ("url", "https://www.businessinsider.com/bill-gates-warns-ai-nightmare-scenario-rising-cyberattacks-2026-12 설명하세요", WEB, "", FETCH, "Gates|게이츠"),
    ("youtube", "https://www.youtube.com/watch?v=AoADQZNlbdQ 을 정리하세요.", "youtube-advisor", "", "transcript|" + FETCH, ""),
    ("youtube", "https://youtu.be/2esNdX4-djY 정리해줘", "youtube-advisor", "", "transcript|" + FETCH, ""),
    ("skill", "socratic tutor를 이용해 oauth 2.1에 대해 이해하고 싶어요.", "", "socratic-tutor", "get_skill_instructions", ""),
    ("skill", "last30days로 agent skill 조사해줘", WEB, "last30days", "last30days|get_skill_instructions", "skill|스킬"),
    ("tool-use", "지금 현재 시각을 알려주세요.", "", "", "get_current_time|execute_code|bash", ""),
    ("tool-use", "1부터 1000까지의 소수의 개수를 코드를 실행해서 확인하세요.", "", "", "execute_code|bash", "168"),
]

with open(Path(__file__).with_name("testcases.csv"), "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f)
    w.writerow(["id", "category", "prompt", "mcp_servers", "skills", "expected_tools", "expected_keywords"])
    for n, row in enumerate(CASES, 1):
        w.writerow([f"TC{n:02d}", *row])
print(len(CASES), "cases")
