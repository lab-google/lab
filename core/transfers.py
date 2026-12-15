"""Typed resource transfer/settlement adapter, never an implied conversion.
The source and destination custodians, quantity, fees and timing must all be explicit.
"""
from fractions import Fraction as F
from core.domain_actions import save

def payload(*,domain,source_resource,destination_resource,minimum,maximum,fixed_fee,proportional_fee,lot,duration,opens,closes,limit_id,limit_count,limit_volume,evidence,conditions,fee_mode="additional"):
    if source_resource==destination_resource:raise ValueError("custody must differ")
    if not evidence or not conditions:raise ValueError("evidence and conditions required")
    mi,ma,fee,rate,lot,volume=map(F,(minimum,maximum,fixed_fee,proportional_fee,lot,limit_volume))
    if not 0<mi<=ma or fee<0 or not 0<=rate<1 or lot<=0 or volume<=0 or duration<1:raise ValueError("transfer limits/timing")
    if fee_mode not in ("additional","deducted"):raise ValueError("fee mode")
    # A deducted fixed fee is reparameterized as net transfer amount; requiring
    # minimum on net is conservative. Exact debit convention is an explicit guard.
    body={"domain":domain,"evidence":list(evidence),"inputs":{source_resource:str(1+rate if fee_mode=="additional" else F(1)/(1-rate))},
          "outputs":{destination_resource:"1"},"fixed_inputs":{source_resource:str(fee if fee_mode=="additional" else fee/(1-rate))} if fee else {},
          "minimum":str(mi),"maximum":str(ma),"lot":str(lot),"duration":duration,"opens":opens,"closes":closes,
          "limit":{"id":limit_id,"max_uses":limit_count,"max_volume":str(volume)},"requires":list(conditions),
          "reviewed":False,"costs_known":False,"exceptions_resolved":False,"validity_known":False}
    return body

def register_transfer(c,primary_evidence,**kwargs):
    body=payload(**kwargs)
    if primary_evidence not in body["evidence"]:raise ValueError("missing primary source")
    return save(c,primary_evidence,"custody_transfer",body)
