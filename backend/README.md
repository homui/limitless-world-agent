# Backend

## Run
```bash
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

## Rebuild knowledge base
Use CLI instead of frontend buttons.

The rebuild pipeline has two stages for every novel:
1. Compress the raw txt into a condensed artifact.
2. Export a structured `NovelKnowledge` object plus a combined knowledge index.

Single txt:
```bash
cd backend
python -m scripts.rebuild_knowledge --book "D:\develop\limitless-world-agent\book\诡秘之主.txt"
```

All txt files under `book/`:
```bash
cd backend
python -m scripts.rebuild_knowledge --all
```

Optional word budget:
```bash
python -m scripts.rebuild_knowledge --all --target-words 40000
```

Outputs:
- `backend/app/data/knowledge_index.json`
- `backend/app/data/rebuild_artifacts/<novel_id>.condensed.json`
- `backend/app/data/rebuild_artifacts/<novel_id>.knowledge.json`
