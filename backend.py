# backend.py
import pandas as pd
import numpy as np
import re
import time
import sqlite3
from typing import List, Dict, Any, Optional, Tuple
from sentence_transformers import SentenceTransformer
import chromadb
import faiss
from langchain.text_splitter import RecursiveCharacterTextSplitter
from sklearn.cluster import KMeans
from sklearn.metrics.pairwise import cosine_similarity
import logging

logger = logging.getLogger(__name__)

# Global variables to store current state for retrieval
current_model = None
current_store_info = None
current_chunks = None
current_embeddings = None
current_metadata = None
current_df = None
current_sql_conn = None

# -----------------------------
# 🔹 SQL Database Support
# -----------------------------
def init_sql_database(df: pd.DataFrame, db_type: str = "sqlite") -> str:
    """Initialize SQL database with the dataframe"""
    start_time = time.time()
    
    if db_type == "sqlite":
        # Use SQLite for simplicity (file-based)
        conn = sqlite3.connect("chunking_data.db")
        df.to_sql("data_table", conn, if_exists="replace", index=False)
        conn.close()
        logger.info(f"SQLite database initialized in {time.time() - start_time:.2f}s")
        return "sqlite://chunking_data.db"
    else:
        # For PostgreSQL/MySQL, we'd use proper connection strings
        # This is a simplified version - in production, use proper database connectors
        logger.info("Using in-memory SQL simulation")
        return "memory"

def natural_language_to_sql(query: str, df: pd.DataFrame) -> str:
    """
    Convert natural language query to SQL using rule-based approach
    """
    query = query.lower().strip()
    
    # Get column names for pattern matching
    columns = [col.lower() for col in df.columns]
    
    # Basic patterns for common queries
    patterns = {
        'select_all': r'.*(show|display|get|find).*(all|everything|records).*',
        'filter_by_value': r'.*(where|from|in|with).*',
        'count': r'.*how many.*',
        'sum': r'.*total.*|.*sum of.*',
        'average': r'.*average.*|.*avg.*',
    }
    
    # Build SELECT clause
    if re.match(patterns['count'], query):
        select_clause = "SELECT COUNT(*)"
    elif re.match(patterns['sum'], query) and any(col in query for col in columns):
        # Find numeric column for sum
        numeric_cols = df.select_dtypes(include=[np.number]).columns
        if len(numeric_cols) > 0:
            col = numeric_cols[0]
            select_clause = f"SELECT SUM({col})"
        else:
            select_clause = "SELECT COUNT(*)"
    elif re.match(patterns['average'], query) and any(col in query for col in columns):
        numeric_cols = df.select_dtypes(include=[np.number]).columns
        if len(numeric_cols) > 0:
            col = numeric_cols[0]
            select_clause = f"SELECT AVG({col})"
        else:
            select_clause = "SELECT *"
    else:
        select_clause = "SELECT *"
    
    # Build WHERE clause
    where_conditions = []
    
    # Look for column-value pairs
    for col in columns:
        # Simple word matching - in production, use more sophisticated NLP
        if col in query:
            # Find values near the column name
            words = query.split()
            if col in words:
                idx = words.index(col)
                # Look for values around the column
                potential_values = words[max(0, idx-3):min(len(words), idx+4)]
                # Remove the column name itself and common stop words
                stop_words = {'is', 'are', 'the', 'a', 'an', 'and', 'or', 'in', 'from', 'with'}
                values = [w for w in potential_values if w != col and w not in stop_words and len(w) > 2]
                
                if values:
                    where_conditions.append(f"{col} LIKE '%{values[0]}%'")
    
    # Add specific pattern matches
    if 'chennai' in query or 'madras' in query:
        city_cols = [col for col in columns if 'city' in col or 'location' in col or 'address' in col]
        if city_cols:
            where_conditions.append(f"{city_cols[0]} LIKE '%chennai%'")
    
    if 'upi' in query or 'payment' in query:
        payment_cols = [col for col in columns if 'payment' in col or 'method' in col or 'type' in col]
        if payment_cols:
            where_conditions.append(f"{payment_cols[0]} LIKE '%upi%'")
    
    if 'customer' in query:
        customer_cols = [col for col in columns if 'customer' in col or 'name' in col or 'user' in col]
        if customer_cols:
            where_conditions.append(f"{customer_cols[0]} IS NOT NULL")
    
    # Build final WHERE clause
    where_clause = ""
    if where_conditions:
        where_clause = " WHERE " + " AND ".join(where_conditions)
    
    sql_query = f"{select_clause} FROM data_table{where_clause} LIMIT 100"
    
    logger.info(f"Converted NL query to SQL: {sql_query}")
    return sql_query

def execute_sql_query(sql_query: str, df: pd.DataFrame) -> pd.DataFrame:
    """Execute SQL query on the dataframe"""
    try:
        # For SQLite
        conn = sqlite3.connect("chunking_data.db")
        result = pd.read_sql_query(sql_query, conn)
        conn.close()
        return result
    except:
        # Fallback: Use pandas query (simplified)
        try:
            # Extract conditions from SQL WHERE clause
            if "WHERE" in sql_query:
                where_part = sql_query.split("WHERE")[1].split("LIMIT")[0].strip()
                # Simple conversion - in production use proper SQL parser
                where_part = where_part.replace("LIKE", "str.contains").replace("=", "==")
                result = df.query(where_part, engine='python')
                return result
            else:
                return df.head(100)
        except:
            return df.head(10)  # Fallback to first 10 rows
# 🔹 Preprocessing
# -----------------------------
def preprocess_basic(df: pd.DataFrame, null_handling="keep", fill_value=None):
    start_time = time.time()
    if null_handling == "drop":
        df = df.dropna().reset_index(drop=True)
    elif null_handling == "fill" and fill_value is not None:
        df = df.fillna(fill_value)
    logger.info(f"Basic preprocessing completed in {time.time() - start_time:.2f}s")
    return df

def preprocess_advanced(df: pd.DataFrame,
                        null_handling="keep", fill_value=None,
                        remove_stopwords=False, lowercase=False,
                        stemming=False, lemmatization=False):
    from nltk.corpus import stopwords
    from nltk.stem import PorterStemmer, WordNetLemmatizer

    start_time = time.time()
    stop_words = set(stopwords.words("english")) if remove_stopwords else set()
    ps = PorterStemmer() if stemming else None
    lm = WordNetLemmatizer() if lemmatization else None

    df = preprocess_basic(df, null_handling, fill_value)

    for col in df.select_dtypes(include=["object"]).columns:
        series = df[col].astype(str)

        if lowercase:
            series = series.str.lower()

        if remove_stopwords or stemming or lemmatization:
            new_vals = []
            for text in series:
                tokens = re.findall(r"\w+", text)
                if remove_stopwords:
                    tokens = [t for t in tokens if t not in stop_words]
                if stemming:
                    tokens = [ps.stem(t) for t in tokens]
                if lemmatization:
                    tokens = [lm.lemmatize(t) for t in tokens]
                new_vals.append(" ".join(tokens))
            series = pd.Series(new_vals)

        df[col] = series

    logger.info(f"Advanced preprocessing completed in {time.time() - start_time:.2f}s")
    return df

# -----------------------------
# 🔹 Chunking
# -----------------------------
def chunk_fixed(df: pd.DataFrame, chunk_size=400, overlap=50):
    start_time = time.time()
    text = "\n".join(df.astype(str).agg(" | ".join, axis=1).tolist())
    splitter = RecursiveCharacterTextSplitter(chunk_size=chunk_size, chunk_overlap=overlap)
    chunks = splitter.split_text(text)
    logger.info(f"Fixed chunking completed in {time.time() - start_time:.2f}s, created {len(chunks)} chunks")
    return chunks

def chunk_recursive_keyvalue(df: pd.DataFrame, chunk_size=400, overlap=50):
    start_time = time.time()
    rows = []
    for _, row in df.iterrows():
        kv_pairs = [f"{c}: {row[c]}" for c in df.columns if pd.notna(row[c])]
        rows.append(" | ".join(kv_pairs))
    big_text = "\n".join(rows)
    splitter = RecursiveCharacterTextSplitter(chunk_size=chunk_size, chunk_overlap=overlap)
    chunks = splitter.split_text(big_text)
    logger.info(f"Recursive KV chunking completed in {time.time() - start_time:.2f}s, created {len(chunks)} chunks")
    return chunks

def chunk_semantic_cluster(df: pd.DataFrame, n_clusters=5):
    """Group rows into clusters based on semantic embeddings of rows."""
    start_time = time.time()
    sentences = df.astype(str).agg(" ".join, axis=1).tolist()
    model = SentenceTransformer("all-MiniLM-L6-v2")
    embs = model.encode(sentences)
    kmeans = KMeans(n_clusters=min(n_clusters, len(sentences)), random_state=42)
    labels = kmeans.fit_predict(embs)

    grouped = {}
    for sent, lab in zip(sentences, labels):
        grouped.setdefault(lab, []).append(sent)

    chunks = [" ".join(v) for v in grouped.values()]
    logger.info(f"Semantic clustering completed in {time.time() - start_time:.2f}s, created {len(chunks)} clusters")
    return chunks

def document_based_chunking(df: pd.DataFrame, key_column: str, 
                          token_limit: int = 2000, 
                          preserve_headers: bool = True) -> Tuple[List[str], List[dict]]:
    """
    Document-based chunking for CSV data - groups by key column and splits by token count
    """
    start_time = time.time()
    
    if key_column not in df.columns:
        raise ValueError(f"Key column '{key_column}' not found in dataframe")
    
    chunks = []
    metas = []
    
    # Group by key column
    grouped = df.groupby(key_column)
    
    chunk_index = 0
    for key_value, group in grouped:
        # Convert group to text representation
        if preserve_headers:
            headers = ", ".join(group.columns.astype(str))
            rows_text = []
            for _, row in group.iterrows():
                row_text = ", ".join([str(val) if pd.notna(val) else "" for val in row])
                rows_text.append(row_text)
            group_text = headers + "\n" + "\n".join(rows_text)
        else:
            rows_text = []
            for _, row in group.iterrows():
                row_text = ", ".join([str(val) if pd.notna(val) else "" for val in row])
                rows_text.append(row_text)
            group_text = "\n".join(rows_text)
        
        # Estimate token count (rough approximation: 4 chars per token)
        token_count = len(group_text) // 4
        
        # Split into chunks if exceeds token limit
        if token_count <= token_limit:
            # Save entire group as one chunk
            chunks.append(group_text)
            metas.append({
                'chunk_index': chunk_index,
                'key_column': key_column,
                'key_value': str(key_value),
                'chunking_method': 'document_based',
                'token_count': token_count,
                'token_limit': token_limit,
                'group_size': len(group),
                'is_subchunk': False
            })
            chunk_index += 1
        else:
            # Split group into sub-chunks
            num_chunks = (token_count // token_limit) + 1
            chunk_size_rows = len(group) // num_chunks
            
            for i in range(num_chunks):
                start_idx = i * chunk_size_rows
                end_idx = (i + 1) * chunk_size_rows if i < num_chunks - 1 else len(group)
                
                if start_idx >= len(group):
                    break
                
                sub_group = group.iloc[start_idx:end_idx]
                
                # Convert sub-group to text
                if preserve_headers:
                    headers = ", ".join(sub_group.columns.astype(str))
                    rows_text = []
                    for _, row in sub_group.iterrows():
                        row_text = ", ".join([str(val) if pd.notna(val) else "" for val in row])
                        rows_text.append(row_text)
                    sub_text = headers + "\n" + "\n".join(rows_text)
                else:
                    rows_text = []
                    for _, row in sub_group.iterrows():
                        row_text = ", ".join([str(val) if pd.notna(val) else "" for val in row])
                        rows_text.append(row_text)
                    sub_text = "\n".join(rows_text)
                
                sub_token_count = len(sub_text) // 4
                
                chunks.append(sub_text)
                metas.append({
                    'chunk_index': chunk_index,
                    'key_column': key_column,
                    'key_value': str(key_value),
                    'chunking_method': 'document_based',
                    'token_count': sub_token_count,
                    'token_limit': token_limit,
                    'group_size': len(group),
                    'subchunk_index': i + 1,
                    'total_subchunks': num_chunks,
                    'is_subchunk': True
                })
                chunk_index += 1
    
    logger.info(f"Document-based chunking completed in {time.time() - start_time:.2f}s, created {len(chunks)} chunks")
    return chunks, metas
# 🔹 Embedding + Storage
# -----------------------------
def embed_texts(chunks, model_name="all-MiniLM-L6-v2"):
    start_time = time.time()
    model = SentenceTransformer(model_name)
    embeddings = model.encode(chunks)
    logger.info(f"Embedding completed in {time.time() - start_time:.2f}s, embedded {len(chunks)} chunks")
    return model, np.array(embeddings).astype("float32")

def store_chroma(chunks, embeddings, collection_name="chunks_collection"):
    start_time = time.time()
    client = chromadb.PersistentClient(path="chromadb_store")
    try:
        client.delete_collection(collection_name)
    except Exception:
        pass
    col = client.create_collection(collection_name)
    col.add(
        ids=[str(i) for i in range(len(chunks))],
        documents=chunks,
        embeddings=embeddings.tolist()
    )
    logger.info(f"Chroma storage completed in {time.time() - start_time:.2f}s, stored {len(chunks)} vectors")
    return {"type": "chroma", "collection": col, "collection_name": collection_name}

def store_faiss(embeddings):
    start_time = time.time()
    d = embeddings.shape[1]
    index = faiss.IndexFlatL2(d)
    index.add(embeddings)
    logger.info(f"FAISS storage completed in {time.time() - start_time:.2f}s, stored {embeddings.shape[0]} vectors")
    return {"type": "faiss", "index": index}

# -----------------------------
# 🔹 Retrieval Functions
# -----------------------------
def retrieve_similar(query: str, k: int = 5):
    """Retrieve similar chunks using the current stored embeddings"""
    global current_model, current_store_info, current_chunks, current_embeddings
    
    start_time = time.time()
    
    if current_model is None or current_store_info is None:
        return {"error": "No model or store available. Run a pipeline first."}
    
    # Encode query
    query_embedding = current_model.encode([query])
    query_arr = np.array(query_embedding).astype("float32")
    
    results = []
    
    if current_store_info["type"] == "faiss":
        # FAISS retrieval
        index = current_store_info["index"]
        distances, indices = index.search(query_arr, k)
        
        for i, (distance, idx) in enumerate(zip(distances[0], indices[0])):
            if idx < len(current_chunks):
                similarity = 1 / (1 + distance)  # Convert distance to similarity
                results.append({
                    "rank": i + 1,
                    "content": current_chunks[idx],
                    "similarity": float(similarity),
                    "distance": float(distance)
                })
    
    elif current_store_info["type"] == "chroma":
        # Chroma retrieval
        collection = current_store_info["collection"]
        chroma_results = collection.query(
            query_embeddings=query_embedding.tolist(),
            n_results=k,
            include=["documents", "distances"]
        )
        
        for i, (doc, distance) in enumerate(zip(
            chroma_results["documents"][0], 
            chroma_results["distances"][0]
        )):
            similarity = 1 / (1 + distance)
            results.append({
                "rank": i + 1,
                "content": doc,
                "similarity": float(similarity),
                "distance": float(distance)
            })
    
    else:
        # Fallback: cosine similarity with raw embeddings
        if current_embeddings is not None:
            similarities = cosine_similarity(query_arr, current_embeddings)[0]
            top_indices = np.argsort(similarities)[-k:][::-1]
            
            for i, idx in enumerate(top_indices):
                results.append({
                    "rank": i + 1,
                    "content": current_chunks[idx],
                    "similarity": float(similarities[idx]),
                    "distance": float(1 - similarities[idx])
                })
    
    logger.info(f"Retrieval completed in {time.time() - start_time:.2f}s, found {len(results)} results")
    return {"query": query, "k": k, "results": results}

def query_sql_database(nl_query: str, df: pd.DataFrame):
    """Convert natural language to SQL and execute query"""
    start_time = time.time()
    
    # Initialize SQL database if not already done
    init_sql_database(df)
    
    # Convert natural language to SQL
    sql_query = natural_language_to_sql(nl_query, df)
    
    # Execute query
    result_df = execute_sql_query(sql_query, df)
    
    logger.info(f"SQL query completed in {time.time() - start_time:.2f}s, returned {len(result_df)} rows")
    
    return {
        "natural_language_query": nl_query,
        "sql_query": sql_query,
        "results": result_df.to_dict('records'),
        "row_count": len(result_df)
    }

# -----------------------------
# 🔹 Export Functions
# -----------------------------
def export_chunks():
    """Export current chunks as text"""
    global current_chunks
    if current_chunks:
        return "\n\n---\n\n".join(current_chunks)
    return ""

def export_embeddings():
    """Export current embeddings as numpy array"""
    global current_embeddings
    return current_embeddings

# -----------------------------
# 🔹 Pipelines
# -----------------------------
def run_fast_pipeline(df):
    global current_model, current_store_info, current_chunks, current_embeddings, current_df
    
    current_df = df.copy()
    
    # Auto preprocess
    df1 = preprocess_basic(df, null_handling="drop")
    # Default: semantic clustering
    chunks = chunk_semantic_cluster(df1)
    model, embs = embed_texts(chunks)
    store = store_faiss(embs)
    
    # Initialize SQL database
    init_sql_database(df1)
    
    # Store for retrieval
    current_model = model
    current_store_info = store
    current_chunks = chunks
    current_embeddings = embs
    
    return {
        "rows": len(df1), 
        "cols": len(df1.columns), 
        "chunks": len(chunks), 
        "stored": store["type"],
        "sql_ready": True,
        "retrieval_ready": True
    }

def run_config1_pipeline(df, null_handling, fill_value, chunk_method,
                         chunk_size, overlap, model_choice, storage_choice, sql_db_type):
    global current_model, current_store_info, current_chunks, current_embeddings, current_df
    
    current_df = df.copy()
    df1 = preprocess_basic(df, null_handling, fill_value)

    if chunk_method == "fixed":
        chunks = chunk_fixed(df1, chunk_size, overlap)
    elif chunk_method == "recursive":
        chunks = chunk_recursive_keyvalue(df1, chunk_size, overlap)
    elif chunk_method == "semantic":
        chunks = chunk_semantic_cluster(df1)
    else:  # document
        key_column = df1.columns[0] if len(df1.columns) > 0 else "id"
        chunks, _ = document_based_chunking(df1, key_column, token_limit=2000)

    model, embs = embed_texts(chunks, model_choice)
    
    if storage_choice == "faiss":
        store = store_faiss(embs)
    else:
        store = store_chroma(chunks, embs, f"config1_{int(time.time())}")

    # Initialize SQL database
    init_sql_database(df1, sql_db_type)
    
    # Store for retrieval
    current_model = model
    current_store_info = store
    current_chunks = chunks
    current_embeddings = embs
    
    return {
        "rows": len(df1), 
        "chunks": len(chunks), 
        "stored": store["type"],
        "sql_ready": True,
        "retrieval_ready": True
    }

def run_deep_pipeline(df, null_handling, fill_value, remove_stopwords,
                      lowercase, stemming, lemmatization,
                      chunk_method, chunk_size, overlap, model_choice, storage_choice, sql_db_type):
    global current_model, current_store_info, current_chunks, current_embeddings, current_df
    
    current_df = df.copy()
    df1 = preprocess_advanced(df, null_handling, fill_value,
                              remove_stopwords, lowercase, stemming, lemmatization)

    if chunk_method == "fixed":
        chunks = chunk_fixed(df1, chunk_size, overlap)
    elif chunk_method == "recursive":
        chunks = chunk_recursive_keyvalue(df1, chunk_size, overlap)
    elif chunk_method == "semantic":
        chunks = chunk_semantic_cluster(df1)
    else:  # document
        key_column = df1.columns[0] if len(df1.columns) > 0 else "id"
        chunks, _ = document_based_chunking(df1, key_column, token_limit=2000)

    model, embs = embed_texts(chunks, model_choice)
    
    if storage_choice == "faiss":
        store = store_faiss(embs)
    else:
        store = store_chroma(chunks, embs, f"deep_{int(time.time())}")

    # Initialize SQL database
    init_sql_database(df1, sql_db_type)
    
    # Store for retrieval
    current_model = model
    current_store_info = store
    current_chunks = chunks
    current_embeddings = embs
    
    return {
        "rows": len(df1), 
        "chunks": len(chunks), 
        "stored": store["type"],
        "sql_ready": True,
        "retrieval_ready": True
    }        