# main.py
from fastapi import FastAPI, UploadFile, File, Form
from fastapi.responses import FileResponse
import pandas as pd
import io
import numpy as np
import tempfile
import os
from backend import (
    run_fast_pipeline, 
    run_config1_pipeline, 
    run_deep_pipeline, 
    retrieve_similar,
    query_sql_database,
    export_chunks,
    export_embeddings
)

app = FastAPI(title="Chunking Optimizer API", version="1.0")

# ---------------------------
# FAST MODE
# ---------------------------
@app.post("/run_fast")
async def run_fast(file: UploadFile = File(...)):
    contents = await file.read()
    df = pd.read_csv(io.BytesIO(contents))
    result = run_fast_pipeline(df)
    return {"mode": "fast", "summary": result}

# ---------------------------
# CONFIG-1 MODE
# ---------------------------
@app.post("/run_config1")
async def run_config1(
    file: UploadFile = File(...),
    null_handling: str = Form("keep"),
    fill_value: str = Form("Unknown"),
    chunk_method: str = Form("recursive"),
    chunk_size: int = Form(400),
    overlap: int = Form(50),
    model_choice: str = Form("all-MiniLM-L6-v2"),
    storage_choice: str = Form("faiss"),
    sql_db_type: str = Form("sqlite")
):
    contents = await file.read()
    df = pd.read_csv(io.BytesIO(contents))
    result = run_config1_pipeline(df, null_handling, fill_value, chunk_method,
                                  chunk_size, overlap, model_choice, storage_choice, sql_db_type)
    return {"mode": "config1", "summary": result}

# ---------------------------
# DEEP CONFIG MODE
# ---------------------------
@app.post("/run_deep")
async def run_deep(
    file: UploadFile = File(...),
    null_handling: str = Form("keep"),
    fill_value: str = Form("Unknown"),
    remove_stopwords: bool = Form(False),
    lowercase: bool = Form(True),
    stemming: bool = Form(False),
    lemmatization: bool = Form(False),
    chunk_method: str = Form("recursive"),
    chunk_size: int = Form(400),
    overlap: int = Form(50),
    model_choice: str = Form("all-MiniLM-L6-v2"),
    storage_choice: str = Form("faiss"),
    sql_db_type: str = Form("sqlite")
):
    contents = await file.read()
    df = pd.read_csv(io.BytesIO(contents))
    result = run_deep_pipeline(df, null_handling, fill_value, remove_stopwords,
                               lowercase, stemming, lemmatization, chunk_method,
                               chunk_size, overlap, model_choice, storage_choice, sql_db_type)
    return {"mode": "deep", "summary": result}

# ---------------------------
# RETRIEVAL ENDPOINTS
# ---------------------------
@app.post("/retrieve")
async def retrieve(query: str = Form(...), k: int = Form(5)):
    """Retrieve similar chunks after running any pipeline"""
    result = retrieve_similar(query, k)
    return result

@app.post("/query_sql")
async def query_sql(nl_query: str = Form(...)):
    """Convert natural language to SQL and query database"""
    from backend import current_df
    if current_df is None:
        return {"error": "No data available. Run a pipeline first."}
    
    result = query_sql_database(nl_query, current_df)
    return result

# ---------------------------
# EXPORT ENDPOINTS
# ---------------------------
@app.get("/export/chunks")
async def export_chunks_file():
    """Export chunks as text file"""
    chunks_text = export_chunks()
    if not chunks_text:
        return {"error": "No chunks available"}
    
    # Create temporary file
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
        f.write(chunks_text)
        temp_path = f.name
    
    return FileResponse(temp_path, filename="chunks.txt", media_type="text/plain")

@app.get("/export/embeddings")
async def export_embeddings_file():
    """Export embeddings as numpy file"""
    embeddings = export_embeddings()
    if embeddings is None:
        return {"error": "No embeddings available"}
    
    # Create temporary file
    with tempfile.NamedTemporaryFile(suffix=".npy", delete=False) as f:
        np.save(f, embeddings)
        temp_path = f.name
    
    return FileResponse(temp_path, filename="embeddings.npy", media_type="application/octet-stream")

# ---------------------------
# HEALTH CHECK
# ---------------------------
@app.get("/")
async def root():
    return {"message": "Chunking Optimizer API is running", "version": "1.0"}

@app.get("/health")
async def health_check():
    return {"status": "healthy"}