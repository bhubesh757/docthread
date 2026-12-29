import sys; sys.path.insert(0,'/tmp/diag')
from dlib import *
W,H=2700,1560
d=D(W,H,'DocThread: cited answers from your own documents, one tenant-filtered pipeline end to end',
 'Every request carries one request_id + tenant_id from the edge to the stream. Runs fully offline with fakes (mock mode); real models, vector DBs and Redis switch on by config. Deploys to any Kubernetes with one Helm chart.')
# lanes
d.zone(40,120,330,1180,'1  Clients','client')
d.zone(400,120,380,1180,'2  Edge and API (FastAPI)','api')
d.zone(810,120,1000,760,'3  Ask pipeline (LangGraph)','ai')
d.zone(810,905,1000,395,'4  Ingest pipeline (workers)','data')
d.zone(1840,120,400,560,'5  Model gateway','llm')
d.zone(1840,705,400,595,'6  Data plane','data')
d.zone(2270,120,390,1180,'7  Ops, evals, deploy','ops')
# clients
for i,(k,n,s,c) in enumerate([('web','Web app (React)','chat, sources, upload,\nadmin, eval dashboard','client'),
 ('sdk','Python SDK','docthread_sdk.Client / AsyncClient\nask(), stream(), ingest()','client'),
 ('rest','REST / curl','/v1/* + OpenAPI at /docs','client'),
 ('mcpc','MCP clients','Claude Desktop, IDEs\nstdio or streamable HTTP','ext'),
 ('cli','docthread CLI','serve, ingest, ask, eval,\nworker, reindex','client'),
 ('adm','Tenant admin','keys, roles, groups,\nbudgets, SSO (OIDC)','human')]):
    d.node(k,60,155+i*190,290,150,n,s,c)
# edge
d.node('gw',420,155,340,150,'Ingress + TLS','any K8s ingress (nginx, Traefik)\nbody limit 25 MB\nrequest_id assigned','api',tag='1')
d.node('auth',420,345,340,150,'AuthN / AuthZ','OIDC SSO, JWT 15 min, hashed API keys\nRBAC: owner, admin, member, viewer\nABAC: tenant + groups on every chunk','sec',tag='2')
d.node('rl',420,535,340,150,'Rate limit + budgets','token bucket per user (429)\ndaily tokens + cost per tenant\nRetry-After header','sec',tag='3')
d.node('rt',420,725,340,150,'Routers','/v1/chat (SSE)  /v1/search\n/v1/documents  /v1/sessions\n/v1/eval  /v1/feedback','api')
d.node('mcps',420,915,340,170,'DocThread MCP server','tools: search, ask,\nlist_documents, get_source\nsame auth + tenant filter\nread-only','api',tag='MCP')
d.node('jobs',420,1115,340,150,'/v1/jobs','job status, retries,\nscheduled re-index,\nstale-document report','api')
for a,b in [('web','gw'),('sdk','gw'),('rest','gw')]: d.link(a,b,c='client')
d.link('mcpc','mcps',c='ext',dashed=True); d.link('cli','gw',sb='b',fb=0.3,c='client',via=[(380,915),(380,330),(522,330)])
d.link('adm','auth',c='human',via=[(375,1130),(375,470)],sb='l',fb=0.8)
d.link('gw','auth','b','t',c='api'); d.link('auth','rl','b','t',c='api'); d.link('rl','rt','b','t',c='api')
# ask pipeline
Y1,Y2,Y3,Y4=155,330,505,690
d.node('ig',830,Y1,230,150,'Input guard','prompt-injection rules\nPII redaction in query\nOWASP LLM01/02','sec',tag='4')
d.node('ca',1080,Y1,230,150,'Cache','exact (hash) then\nsemantic (cos >= 0.95)\nkeyed by tenant + groups','data',tag='5')
d.node('me',1330,Y1,230,150,'Memory','session history\nsummary under budget\nfollow-up rewrite','data',tag='6')
d.node('ro',1580,Y1,210,150,'Router','chat | docs | sql\n| web | calculator\nLLM or rules','ai',tag='7',focal=True)
d.node('qt',830,Y2,230,150,'Query transform','rewrite, multi-query,\nHyDE, decompose','ai',tag='8')
d.node('hy',1080,Y2,230,150,'Hybrid search','vector top 20 + BM25 top 20\nweighted RRF (k=60)\nfilter: tenant AND groups','data',tag='9',focal=True)
d.node('rr',1330,Y2,230,150,'Rerank','cross-encoder or LLM\nor lexical (offline)\nkeep top 5','ai',tag='10')
d.node('gr',1580,Y2,210,150,'Grade (CRAG)','relevant? yes: go on\nno: retry rewrite once\nthen web fallback','ai',tag='11')
d.node('sql',830,Y3,230,150,'Text-to-SQL','read-only, SELECT only\nsqlglot validation\nrow limit 200, 5 s','ai')
d.node('web2',1080,Y3,230,150,'Web search','off by default\nresults screened\nlike documents','ext')
d.node('mm',1330,Y3,230,150,'Multimodal','PDF tables as text\nimages via vision model\nCSV as SQL tables','ai')
d.node('ctx',1580,Y3,210,150,'Context builder','screen retrieved text\nparent chunks\ntoken budget','sec')
d.node('gen',830,Y4,470,160,'Generate','versioned YAML prompt (answer@v2)\nstructured output: answer, citations[], confidence\n"I don\'t know" when evidence is weak','ai',tag='12',focal=True)
d.node('oc',1320,Y4,470,160,'Output checks + stream','citations must map to retrieved chunk ids\ngrounding score, PII redaction\nSSE: token, sources, done (request_id)','sec',tag='13')
for a,b in [('ig','ca'),('ca','me'),('me','ro')]: d.link(a,b,c='ai')
d.link('rt','ig',sb='l',fb=0.7,c='api',via=[(790,800),(790,260)])
d.link('ro','qt',sa='b',sb='t',c='ai',via=[(1685,315),(945,315)],label='docs',lpos=(1300,315))
for a,b in [('qt','hy'),('hy','rr'),('rr','gr')]: d.link(a,b,c='ai')
d.link('gr','ctx','b','t',c='ai')
d.link('ctx','gen',sa='b',sb='t',fb=0.5,c='ai',via=[(1685,670),(1065,670)])
d.link('gen','oc',c='ai')
d.link('oc','rt',sa='b',sb='r',c='client',via=[(1555,875),(785,875),(785,800)],label='streamed answer',lpos=(1150,875))
# ingest
d.node('up',830,940,180,160,'I1 Upload','POST /v1/documents\nsha256 dedupe\njob queued','data')
d.node('pii',1025,940,180,160,'I2 PII scan','emails, phones,\ncards, IDs:\nredact or reject','sec')
d.node('ld',1220,940,180,160,'I3 Load','registry: md txt pdf\nhtml docx csv xlsx\njson','data')
d.node('ch',1415,940,180,160,'I4 Chunk','recursive | markdown\n| semantic | fixed\nsize 800, overlap 120','data')
d.node('em',1610,940,180,160,'I5 Embed','batched 64\nmetadata: tenant,\ngroups, page, hash','llm')
d.node('wr',830,1130,960,150,'I6 Single writer: index worker (RQ, retries 3, backoff)','deletes the old chunks of a source, then upserts new ones into vector store + BM25\nre-index goes into a new collection, then the alias switches (zero downtime)\nonly this worker writes the indexes; API and MCP only read; cron re-index + stale report','sec',tag='WRITES',focal=True)
for a,b in [('up','pii'),('pii','ld'),('ld','ch'),('ch','em')]: d.link(a,b,c='data')
d.link('em','wr',sa='b',sb='t',fb=0.9,c='sec',width=2.4)
d.link('jobs','up',sb='l',c='api',via=[(800,1190),(800,1020)])
# model gateway
d.node('llm',1860,155,360,170,'LLM providers','fake (offline, default)\nOpenAI, Anthropic, Ollama\nvia one LLM protocol','llm')
d.node('rel',1860,345,360,170,'Reliability','retry + jittered backoff\ntimeout 30 s, circuit breaker\nfallback model chain','llm')
d.node('emb',1860,535,360,125,'Embeddings','hash (offline), OpenAI,\nsentence-transformers','llm')
d.link('gen','llm',sa='r',sb='l',fa=0.3,fb=0.8,c='llm',dashed=True,via=[(1815,738),(1815,291)])
d.link('llm','rel','b','t',c='llm')
# data plane
d.node('vs',1860,740,360,130,'Vector store','memory | Chroma | Qdrant\n| pgvector (config switch)','data')
d.node('pg',1860,890,360,130,'Postgres / SQLite','tenants, users, keys, docs,\nsessions, jobs, feedback','data')
d.node('rd',1860,1040,360,110,'Redis','queue, cache, rate limits\n(in-memory fallback)','data')
d.node('sqd',1860,1170,360,110,'Sample SQL DB','made-up outage + billing\ntables (read-only role)','data')
d.link('wr','vs',sa='r',sb='l',fa=0.3,c='sec',width=2.4,label='upsert',via=[(1815,1175),(1815,805)])
d.link('hy','vs',sa='r',sb='t',fa=0.8,c='data',dashed=True,via=[(1310,420),(1310,322),(1825,322),(1825,725),(2040,725)],label='read: filtered search',lpos=(1700,693))
# ops
d.node('obs',2290,155,350,170,'Observability','Grafana AI dashboards: latency,\ntokens, cost, quality, guardrail hits\nPrometheus + OTel traces + JSON logs','ops')
d.node('h1',2290,345,350,120,'H1  API probes','/healthz live, /readyz\nchecks DB, store, queue','ops')
d.node('h2',2290,485,350,120,'H2  Prometheus alerts','p95 > 4 s, 5xx > 2%,\nqueue age > 10 min','ops')
d.node('ev',2290,625,350,170,'Evaluation gate','golden set + synthetic Qs\nhit rate, recall@k, MRR,\nprecision@k, judge\nCI fails below threshold','ops')
d.node('ci',2290,815,350,150,'CI/CD (GitHub Actions)','ruff, mypy, pytest,\neval gate, Docker build,\nhelm lint, Trivy','ops')
d.node('helm',2290,985,350,150,'Helm chart: bring your cluster','api, worker, web, mcp\nHPA, PDB, NetworkPolicy\nexternal or bundled data','ops',focal=True)
d.node('fb',2290,1155,350,125,'Feedback','thumbs up/down per answer\nfeeds eval set','ops')
# failures note
d.note(830,1330-0,960,'Failures: guard blocks -> 400 with reason (no model call). Budget or rate limit hit -> 429 + Retry-After. Model times out -> retry 2x, then\nfallback model, then "service degraded" answer. No chunk passes grading -> one rewrite, then web (if on), else "I don\'t know".\nCitation points to a chunk not retrieved -> answer rejected and regenerated once. Ingest job fails -> 3 retries, then status=failed, old chunks kept.','sec')
d.note(1840,1330,820,'Writes are red. Only the index worker writes vectors and BM25. Answers never write indexes.\nAuth: API keys stored as SHA-256 hashes, JWT HS256/RS256, secrets in K8s Secrets / env.\nMCP is used only for DocThread\'s own read tools (search, ask). No model gets a write tool.','human')
d.legend(y=H-30)
d.save('/tmp/diag/00-end-to-end-architecture')
