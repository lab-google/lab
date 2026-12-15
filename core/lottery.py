"""Parse each game's own published award table. Historical accounting only."""
import re
from fractions import Fraction
from bs4 import BeautifulSoup

EXPECTED={
 "威力彩":("頭獎 貳獎 參獎 肆獎 伍獎 陸獎 柒獎 捌獎 玖獎 普獎",True),
 "大樂透":("頭獎 貳獎 參獎 肆獎 伍獎 陸獎 柒獎 普獎",True),
 "今彩539":("頭獎 貳獎 參獎 肆獎",False),
 "3星彩":("壹獎 貳獎 參獎",False),
 "4星彩":("壹獎 貳獎 參獎",False),
 "49樂合彩":("四合 三合 二合",False),
 "39樂合彩":("四合 三合 二合",False),
}
def parse(raw):
    text=" ".join(BeautifulSoup(raw,"html.parser").stripped_strings)
    parts=re.split(r"遊\s*戲\s*(?=威力彩|大樂透|今彩539|3星彩|4星彩|49樂合彩|39樂合彩)",text)
    results=[];errors=[]
    for part in parts[1:]:
        head=re.match(r"\s*(威力彩|大樂透|今彩539|3星彩|4星彩|49樂合彩|39樂合彩)\s*期\s*別\s*第\s*(\d+)\s*期",part)
        if not head:continue
        name,issue=head.groups()
        sales=re.search(r"本期銷售總額\s*新臺幣\s*([\d,]+)",part)
        try:
            if not sales:raise ValueError("no sales")
            # Delimit to this game's result table before explanatory notes.
            table=part.split("本期獎金分配",1)[1]
            table=re.split(r"註\s*[：:]",table,maxsplit=1)[0]
            labels,winners_first=EXPECTED[name];labels=labels.split()
            # Confirm the stated column order, never infer it from row lengths.
            compact=re.sub(r"\s+","",table)
            if winners_first:
                if "中獎注數每注中獎獎金" not in compact:raise ValueError("header")
            elif not re.search(r"(?:每注|單注)中獎獎金中獎注數",compact):
                raise ValueError("header")
            pattern=r"(?<!\w)("+ "|".join(labels)+r")(?=\s)"
            chunks=re.split(pattern,table)
            if chunks[1::2]!=labels:raise ValueError("tier mismatch")
            tiers=[]
            for label,row in zip(chunks[1::2],chunks[2::2]):
                nums=re.findall(r"(?<![\d,])\d[\d,]*(?![\d,])",row)
                if len(nums)<2:raise ValueError("missing row values")
                x,y=[int(n.replace(",","")) for n in nums[-2:]]
                winners,prize=(x,y) if winners_first else (y,x)
                tiers.append({"tier":label,"winning_tickets":winners,"award_per_ticket":prize})
            total=sum(r["winning_tickets"]*r["award_per_ticket"] for r in tiers)
            revenue=int(sales.group(1).replace(",",""))
            if revenue<=0:raise ValueError("invalid sales")
            results.append({"game":name,"issue":issue,"sales":revenue,"awarded_before_tax":total,"historical_award_sales_ratio":str(Fraction(total,revenue)),"tiers":tiers})
        except (ValueError,IndexError) as e:errors.append({"game":name,"issue":issue,"error":str(e)})
    if len({x["game"] for x in results})!=len(results):raise ValueError("duplicate game")
    if len(results)>1 and len({x["awarded_before_tax"] for x in results})==1:
        return {"status":"SCHEMA_UNKNOWN","observations":[],"errors":[{"error":"all games share the same award total"}]}
    return {"status":"ANALYZED" if len(results)==len(EXPECTED) else ("PARTIAL" if results else "SCHEMA_UNKNOWN"),"observations":results,"errors":errors,"limitation":"historical announced award totals; not actual redemptions, future expectation, or guaranteed income"}
