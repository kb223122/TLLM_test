"""Compact, deterministic and provenance-preserving serialization of RDF slices."""
import hashlib
import json
from collections import defaultdict
from rdflib import Literal, URIRef
from rdflib.namespace import RDF, RDFS
from urllib.parse import unquote

def leaf(uri):
    return unquote(str(uri).rsplit("#",1)[-1].rsplit("/",1)[-1])

def identifier(uri):
    return "n_" + hashlib.sha256(str(uri).encode()).hexdigest()[:12]

def compact_predicate(uri):
    for prefix, ns in (("brick","https://brickschema.org/schema/Brick#"),
                       ("phys","https://w3id.org/thermollm/physics#"),
                       ("ref","https://brickschema.org/schema/Brick/ref#"),
                       ("ext","urn:sinergym-brick-ext#")):
        if str(uri).startswith(ns):
            return prefix+":"+unquote(str(uri)[len(ns):])
    if uri == RDF.type: return "rdf:type"
    if uri == RDFS.label: return "rdfs:label"
    return str(uri)

def serialize(triples):
    nodes, facts, links = {}, defaultdict(dict), []
    for s,p,o in sorted(triples,key=lambda t: tuple(map(str,t))):
        sid = identifier(s)
        nodes[sid] = str(s)
        pred = compact_predicate(p)
        if p == RDF.type:
            facts[sid].setdefault(pred,[]).append(compact_predicate(o))
        elif isinstance(o, Literal):
            val = o.toPython()
            if not isinstance(val,(str,int,float,bool)):
                val = str(o)
            facts[sid].setdefault(pred,[]).append(val)
        elif isinstance(o,URIRef):
            oid = identifier(o)
            nodes[oid] = str(o)
            links.append([sid,pred,oid])
    facts = {key:{p:vs[0] if len(vs)==1 else vs for p,vs in props.items()}
             for key,props in facts.items()}
    return {"facts":facts,"relationships":links}, nodes

def dumps(context):
    return json.dumps(context,ensure_ascii=True,sort_keys=True,separators=(",",":"),allow_nan=False)
