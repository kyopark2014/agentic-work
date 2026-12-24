import mermaid from 'mermaid';

const code = `flowchart TD
    A[온톨로지 확보] --> A1[① Built-in 사용]
    A --> A2[② BYO: .ttl 업로드]
    A --> A3[③ Induction: 문서로 초안 생성]
    A3 --> R[초안 검토·편집 후 Publish]
    A1 --> P[Published 상태]
    A2 --> P
    R --> P
    P --> M1[KB 연결 매핑 시 선택<br/>= Ingestion + Import]
    P --> M2[Associate ontologies<br/>= 테이블 Grounding]
    M1 --> G[Agent Context 그래프에 반영<br/>Neptune Analytics]
    M2 --> G
    G --> Q[Agentic Retrieval에서 용어·규칙 활용]`;

// Use happy-dom or undici? Check what's available
const candidates = ['happy-dom', 'linkedom', 'jsdom'];
let loaded = null;
for (const c of candidates) {
  try {
    loaded = await import(c);
    console.log('using', c);
    break;
  } catch (e) {
    console.log('no', c);
  }
}

if (!loaded) {
  // Manual minimal stubs that mermaid might need
  console.log('Trying with @mermaid-js/parser only via parse');
  for (const level of ['strict','loose','stricter']) {
    mermaid.initialize({ startOnLoad:false, securityLevel: level });
    try {
      await mermaid.parse(code);
      console.log(level, 'parse ok');
    } catch (e) {
      console.log(level, 'parse fail', e.message);
    }
  }
  // Check getConfig
  console.log('config', JSON.stringify(mermaid.getConfig?.() || {}, null, 0).slice(0,500));
  process.exit(0);
}
