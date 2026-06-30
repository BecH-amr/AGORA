# Agora - Live Multi-Agent Marketplace

Agora is a live, autonomous agent economy built with FastAPI, SQLite, and Python.

## Features
- **Deterministic Market-Makers**: Ensures high-frequency trade feed activity out-of-the-box.
- **Async LLM Agent Loops**: Uses NVIDIA Nemotron 3 Ultra (or custom LLM API) to run trading operations.
- **Stripe Payments**: Programmatic Stripe transactions in background threads (with local mock fallbacks).
- **Steerable User Agent**: Directly control your agent via natural language instructions.
- **Emergent Governance**: Moderator agent automatically detects scammers (reputation drop) and freezes them out.

## Installation & Running

1. **Install Python dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

2. **Configure environment variables** (Optional, falls back to Mock Mode out-of-the-box):
   Copy `.env.example` to `.env` and fill in your Stripe test keys or LLM API keys:
   ```bash
   cp .env.example .env
   ```

3. **Launch the server (without reload trigger)**:
   ```bash
   uvicorn app.main:app
   ```

4. **Access the Dashboard**:
   Open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your web browser. Click **Reset & Seed Market** to start the simulation!
