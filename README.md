# EKG-MAS-Earthwork-Carbon
A knowledge graph-augmented multi-agent LLM framework for automated earthwork operational carbon assessment. Extends IFC4x3 with earthwork-specific schema, transforms it into a Neo4j knowledge graph, and deploys GPT-powered agents with graph-grounded function calling to eliminate hallucination.

## Overview
Earthwork operations account for up to 85% of construction-stage emissions due to intensive use of heavy equipment resources, yet carbon assessment remains manual and time-intensive. This repository contains the implementation of **EKG-MAS**, a knowledge graph-augmented multi-agent LLM framework for automated resource-level operational carbon assessment in earthwork construction.

The framework extends the IFC4x3 schema with earthwork-specific task types, equipment resource classifications, and custom property sets, transforms the enriched model into a queryable **Earthwork Carbon Knowledge Graph (EKG)** stored in Neo4j, and deploys an LLM multi-agent system with graph-grounded function calling to eliminate hallucination at the calculation level.

## System Architecture

The framework consists of four core components:

1. **IFC schema extension** : earthwork-specific task types, resource classifications, and custom property sets
2. **Earthwork Carbon Knowledge Graph (EKG)**: Neo4j-based graph storing spatial–activity–resource relationships
3. **Multi-agent LLM system**: EarthworkSupervisor + five specialist agents (TransportAgent, CompactionAgent, ExcavationAgent, AnalystAgent, SensitivityAgent)
4. **Deterministic carbon calculation functions**: graph-grounded transport, compaction, and excavation formulas

---


## Requirements

- Python 3.9+
- Neo4j Desktop or Neo4j Community Edition
- OpenAI API key (GPT-4o or GPT-5)

Install Python dependencies:

```bash
pip install -r requirements.txt
```

**requirements.txt:**
streamlit
pandas
neo4j
nest_asyncio
openai-agents
plotly
ifcopenshell
---

## Setup Instructions

### 1. Load the EKG into Neo4j

Stop your Neo4j database, then run:

```bash
neo4j-admin database load neo4j --from-path=/path/to/neo4j.dump --overwrite-destination=true
```

Start Neo4j and verify the graph is loaded by running in Neo4j Browser:

```cypher
MATCH (n) RETURN count(n)
```

### 2. Configure credentials

In `earthwork_core.py`, set your Neo4j connection details:

```python
NEO4J_URI = "bolt://localhost:7687"
NEO4J_USERNAME = "neo4j"
NEO4J_PASSWORD = "your_password"
```

### 3. Run the Streamlit app

```bash
python -m streamlit run app.py
```

Open `localhost:8501` in your browser. Enter your OpenAI API key and Neo4j credentials in the sidebar and click **Connect system**.

---

## Usage

Once connected, submit natural language queries through the conversational interface.

## License

This project is licensed under the MIT License.

---

## Contact

For questions or collaboration, please open an issue or contact muhammadshoaib5308@gmail.com
