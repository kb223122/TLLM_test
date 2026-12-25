"""Opt-in orchestration bridge for the existing Sinergym controller."""
from __future__ import annotations
from pathlib import Path
from time import perf_counter
from datetime import datetime
import json
from rdflib.namespace import RDFS
from .kg_retriever import KGContextRetriever
from .kg_context_formatter import identifier
from .hypothesis_schema import require, finite, canonical
from .hypothesis_registry import HypothesisRegistry
from .hypothesis_generator import HypothesisGenerator,ModelReply
from .hypothesis_verifier import HypothesisVerifier
from .hypothesis_diagnosis import HypothesisDiagnostician
from .operational_history import OperationalHistory
from .control_decision import ControlDecision,ControlConfig
from .control_context import ControlContextConfig

class LoggedAuxiliaryModel:
    """Same frozen model/client; independent logs for generation and diagnosis calls."""
    def __init__(self,client,model,model_kwargs,log_path):
        self.client=client; self.model=model; self.kwargs=dict(model_kwargs)
        self.path=Path(log_path); self.path.parent.mkdir(parents=True,exist_ok=True)
        self.step=None; self.rows=[]
    def for_stage(self,stage):
        def complete(messages):
            t=perf_counter()
            row={"step":self.step,"stage":stage,"requested_model":self.model,
                 "messages":messages,"raw_response":None,"response_id":None,
                 "model":None,"input_tokens":None,"output_tokens":None,"finish_reason":None,
                 "success":False,"error":None}
            try:
                response=self.client.chat.completions.create(model=self.model,messages=messages,
                    response_format={"type":"json_object"},**self.kwargs)
                usage=getattr(response,"usage",None); choice=response.choices[0]
                row.update(model=getattr(response,"model",self.model),response_id=getattr(response,"id",None),
                           raw_response=choice.message.content or "",finish_reason=getattr(choice,"finish_reason",None),
                           input_tokens=getattr(usage,"prompt_tokens",None),output_tokens=getattr(usage,"completion_tokens",None))
                if row["finish_reason"]!="stop": raise RuntimeError("Incomplete auxiliary model response")
                row["success"]=True
                return ModelReply(row["raw_response"],{k:row[k] for k in ("model","response_id","input_tokens","output_tokens")})
            except Exception as exc:
                row["error"]=f"{type(exc).__name__}: {exc}"[:300]
                raise
            finally:
                row["latency_seconds"]=round(perf_counter()-t,6)
                with self.path.open("a",encoding="utf-8") as f: f.write(canonical(row)+"\n")
                self.rows.append({k:v for k,v in row.items() if k not in ("messages","raw_response")})
        return complete
    def summary(self,input_price=0.,output_price=0.):
        rows=self.rows
        known=[r for r in rows if isinstance(r["input_tokens"],int) and isinstance(r["output_tokens"],int)]
        inp=sum(r["input_tokens"] for r in known); out=sum(r["output_tokens"] for r in known)
        return {"attempted":len(rows),"completed":sum(r["success"] for r in rows),
                "generation_calls":sum(r["stage"]=="hypothesis_generation" for r in rows),
                "diagnosis_calls":sum(r["stage"]=="diagnosis" for r in rows),
                "calls_with_token_usage":len(known),"known_input_tokens":inp,"known_output_tokens":out,
                "known_token_cost_usd":(inp*input_price+out*output_price)/1e6,
                "latency_seconds":sum(r["latency_seconds"] for r in rows)}

class RevisedRuntime:
    def __init__(self,*,kg_path,weather_filename,zone_names,output_dir,scope,
                 control_config=None,context_config=None,auxiliary=None):
        self.retriever=KGContextRetriever(kg_path)
        self.weather=Path(weather_filename).name
        require(self.weather in self.retriever.sites,"active simulator weather must match the KG")
        labels={}
        for z in self.retriever.controlled:
            label=str(self.retriever.graph.value(z,RDFS.label))
            require(label not in labels,"ambiguous controlled zone label")
            labels[label]=identifier(z)
        require(set(zone_names)==set(labels) and len(zone_names)==len(labels),"KG/control zone mapping mismatch")
        self.zone_names=tuple(zone_names); self.zone_ids={name:labels[name] for name in self.zone_names}
        self.output_dir=Path(output_dir); self.output_dir.mkdir(parents=True,exist_ok=True)
        self.registry=HypothesisRegistry(self.output_dir/"hypothesis_registry.json",scope)
        require(not self.registry.data["operational_frames"] and not self.registry.data["records"],
                "revised controller requires a fresh episode registry")
        self.history=OperationalHistory()
        self.control=ControlDecision(control_config,context_config)
        self.verifier=HypothesisVerifier(self.registry)
        self.auxiliary=auxiliary
        self.generator=HypothesisGenerator(auxiliary.for_stage("hypothesis_generation"),self.registry) if auxiliary else None
        self.diagnostician=HypothesisDiagnostician(auxiliary.for_stage("diagnosis"),self.registry,self.retriever) if auxiliary else None
        self.last_payload=None; self.last_stage=None
        self.last_step=None

    def update_evidence(self,step,values,timestamp):
        self.last_payload=None; self.last_step=step
        self.last_stage={"step":step,"verification":None,"generation":None,"diagnosis":None}
        r=self.retriever.retrieve(values,self.weather,timestamp)
        self.history.observe(step,r)
        self.last_stage["verification"]=self.verifier.run(self.history,step)
        if self.auxiliary:
            self.auxiliary.step=step
            self.last_stage["generation"]=self.generator.run(r,step)
            self.last_stage["diagnosis"]=self.diagnostician.run(r,self.history,step)
        return r

    def prepare(self,step,values,timestamp):
        r=self.update_evidence(step,values,timestamp)
        messages,payload=self.control.messages(r,self.history,self.registry,step)
        self.last_payload=payload
        return messages,payload

    def parse(self,raw,finish_reason):
        require(finish_reason=="stop","incomplete control model response")
        require(self.last_payload is not None,"no current control context")
        d=self.control.parse(raw,self.last_payload)
        reasoning={name:d["justification"][z]["summary"] for name,z in self.zone_ids.items()}
        plans={name:d["five_step_plan"][z] if self.control.cfg.five_step_planning else [d["actions"][z]]
               for name,z in self.zone_ids.items()}
        return reasoning,plans,d

    def record_transition(self,step,reported_action,completed):
        """Use environment-acknowledged vector, not an unexecuted model plan."""
        if not completed or reported_action is None or step not in self.history.frames: return False
        require(len(reported_action)==2*len(self.zone_names),"reported simulator action length mismatch")
        pairs={self.zone_ids[name]:[float(reported_action[2*i]),float(reported_action[2*i+1])]
               for i,name in enumerate(self.zone_names)}
        self.history.record_applied(step,pairs)
        return True

    def finalize_observation(self,step,values,timestamp):
        r=self.retriever.retrieve(values,self.weather,timestamp)
        self.history.observe(step,r)
        return self.verifier.run(self.history,step)
