from rdflib import Graph, Namespace, Literal, RDF, RDFS, URIRef
from rdflib.namespace import SKOS
from urllib.parse import quote  # For URL-escaping
import logging
import os
import re
import sys
from datetime import datetime # Added import for datetime

# Flask and Prometheus imports
from flask import Flask, jsonify, make_response
from prometheus_client import generate_latest, Counter, Gauge, Histogram, Summary, CONTENT_TYPE_LATEST

# Import shared functions
sys.path.append(os.path.dirname(sys.path[0]))
DHWBinDir = '/Users/davidhyland-wood/bin'
sys.path.insert(1, DHWBinDir)
from ethOntologyUtilities import * # Assuming this module exists and works

# Base IRI for the SKOS vocabulary
base_iri = "http://www.consensys.net/ethereum-skos#"

# Create a new RDF graph (global to be accessible by Flask routes and processing)
g = Graph()

# Define the SKOS namespace and Ethereum namespace
EX = Namespace(base_iri)

# Config
script = "mk_skos.py"
ontology_file = "eip-ontology.txt"
OntologyDir = '/Users/davidhyland-wood/Documents/GitHub/ethereum-eips-ontology'
ontology_path = os.path.join(OntologyDir, ontology_file)
term_eips_relationships_file = 'eip-ontology-terms-EIP-relationships.txt'
term_eips_relationships = {} # Global dictionary
LogFileDir = '/Users/davidhyland-wood/Desktop'

# Logger
logger = logging.getLogger()
log_file = os.path.join(LogFileDir, "mk_skos.log")

# --- Flask Application Setup ---
app = Flask(__name__)

# --- Prometheus Metrics Setup ---
skos_processing_duration_seconds = Histogram(
    'skos_processing_duration_seconds',
    'Duration of SKOS ontology processing in seconds',
    buckets=[0.1, 0.5, 1.0, 5.0, 10.0, 30.0, 60.0, float('inf')]
)
skos_operations_total = Counter(
    'skos_operations_total',
    'Total number of SKOS ontology processing operations'
)
skos_concepts_created_total = Counter(
    'skos_concepts_created_total',
    'Total number of SKOS concepts created'
)
skos_eips_linked_total = Counter(
    'skos_eips_linked_total',
    'Total number of EIPs linked to SKOS concepts'
)
skos_validation_errors_total = Counter(
    'skos_validation_errors_total',
    'Total number of validation or parsing errors during SKOS processing'
)
skos_current_concepts_count = Gauge(
    'skos_current_concepts_count',
    'Current number of unique SKOS concepts in the graph'
)
skos_graph_triples_count = Gauge(
    'skos_graph_triples_count',
    'Current number of triples in the SKOS graph'
)
skos_last_processing_timestamp = Gauge(
    'skos_last_processing_timestamp_seconds',
    'Timestamp of the last successful SKOS ontology processing'
)


# --- Flask Routes ---
@app.route('/metrics')
def metrics():
    """Exposes Prometheus metrics."""
    response = make_response(generate_latest(), 200)
    response.headers['Content-Type'] = CONTENT_TYPE_LATEST
    return response

@app.route('/health')
def health():
    """Health check endpoint."""
    return jsonify({"status": "UP"}), 200

# --- Core SKOS Processing Logic ---

# Function to create SKOS concepts and their relations
def create_skos_concept(normterm, term_escaped, definition):
    global g
    global term_eips_relationships
    
    logger.debug(f"In create_skos_concept():")
    logger.debug(f"\tTerm-EIP mapping: {term_eips_relationships}")
    
    # Create a concept URIRef with the escaped term
    concept = URIRef(base_iri + term_escaped)
    
    # Add triples for the concept, its label, and definition
    g.add((concept, RDF.type, SKOS.Concept))
    g.add((concept, SKOS.prefLabel, Literal(normterm)))
    g.add((concept, SKOS.definition, Literal(definition)))
    skos_concepts_created_total.inc() # Metric: concept created

    # Look for EIP related to this term and create links if found
    logger.debug(f"Evaluating *{normterm}*:")
        
    if normterm in term_eips_relationships:
        for eip in term_eips_relationships[normterm]:
            eip_lower = eip.lower()
            eip_url = 'https://github.com/ethereum/EIPs/blob/master/EIPS/' + eip_lower + '.md'
            g.add((concept, SKOS.broader, URIRef(eip_url)))
            skos_eips_linked_total.inc() # Metric: EIP linked
            logger.debug(f"\tAdded '{eip_url}'")
    else:
        logger.debug(f"\tTerm {normterm} has no related EIPs")

    return concept
	
@skos_processing_duration_seconds.time() # Metric: Measure processing duration
def process_ontology():
    """
    Encapsulates the main SKOS ontology generation logic.
    This function will be run on application startup.
    """
    global term_eips_relationships
    global g # Ensure we're modifying the global graph
    
    skos_operations_total.inc() # Metric: processing operation started
    
    # Clear graph before processing if it's not the first run (e.g., if triggered later)
    # For initial run, this is not strictly necessary but good practice for robustness
    g = Graph() # Reinitialize graph for a clean run
    g.bind("skos", SKOS)
    g.bind("rdfs", RDFS)
    g.bind("ex", EX)
    
    establish_logger(logger, log_file)  # Configure logging details
    
    logger.info(f"-----------------------------------------")
    logger.info(f"{script}: Started SKOS ontology processing at {datetime.now()}")
    logger.info(f"-----------------------------------------")
    
    # Keep track of terms seen
    terms = {}
    
    # Get a mapping of terms to EIPs
    try:
        term_eips_relationships = read_term_eips_relationships(OntologyDir, term_eips_relationships_file) # a dict
        logger.debug(f"Term-EIP mapping: {term_eips_relationships}")
    except Exception as e:
        logger.error(f"Failed to read term-EIP relationships: {e}")
        skos_validation_errors_total.inc()
        # It might be appropriate to exit or raise here if this is critical
        return 

    # Parse the ontology file
    try:
        with open(ontology_path, 'r') as file:
            lines = file.readlines()
    except FileNotFoundError:
        logger.error(f"Ontology file not found: {ontology_path}")
        skos_validation_errors_total.inc()
        return
    except Exception as e:
        logger.error(f"Error reading ontology file {ontology_path}: {e}")
        skos_validation_errors_total.inc()
        return

    # Process each line in the ontology
    for line in lines:
        if len(line) > 5:
            try:
                # Split the line into term and definition
                term, definition = line.strip().split(":", 1)
                
                # Normalise term's case
                normterm = term.title()
                # URL-escape the term for safe usage in the URI
                term_escaped = quote(normterm.strip())

                if term_escaped not in terms:
                    # Create a SKOS concept for the term
                    concept = create_skos_concept(normterm, term_escaped, definition.strip())
                    # Keep track of terms seen
                    newterm = {term_escaped: concept}
                    terms.update(newterm)
                else:
                    # Add the definition to the previously-seen term's concept
                    concept = terms.get(term_escaped)
                    g.add((concept, RDFS.comment, Literal(definition)))
            except ValueError:
                logger.warning(f"Skipping malformed line: {line.strip()}")
                skos_validation_errors_total.inc() # Metric: parsing error
            except Exception as e:
                logger.error(f"Error processing line '{line.strip()}': {e}")
                skos_validation_errors_total.inc() # Metric: general processing error
        else:
            logger.debug(f"Skipping short line: {line.strip()}")

    # Update Gauge metrics after processing
    skos_current_concepts_count.set(len(terms))
    skos_graph_triples_count.set(len(g))
    skos_last_processing_timestamp.set(datetime.now().timestamp())

    # Save the SKOS vocabulary to a file
    os.chdir(OntologyDir)
    output_file = "eip-ontology-skos.ttl"
    try:
        g.serialize(destination=output_file, format="turtle")
        print(f"SKOS vocabulary has been saved as '{output_file}'.")
        logger.info(f"SKOS vocabulary saved to '{output_file}'.")
    except Exception as e:
        logger.error(f"Failed to save SKOS vocabulary to '{output_file}': {e}")
        skos_validation_errors_total.inc() # Metric: serialization error
        
    logger.info(f"-----------------------------------------")
    logger.info(f"{script}: Finished SKOS ontology processing at {datetime.now()}")
    logger.info(f"-----------------------------------------")


if __name__ == "__main__":
    # Perform initial SKOS processing when the application starts
    print("Starting initial SKOS ontology processing...")
    process_ontology()
    print("Initial SKOS ontology processing complete. Starting Flask app...")
    
    # Start the Flask application
    # Host on 0.0.0.0 to be accessible from outside the container/localhost
    app.run(host='0.0.0.0', port=5000)