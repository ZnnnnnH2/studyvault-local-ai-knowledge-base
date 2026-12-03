"""Measure a heavily repeated 150,000-code-point lecture and verify its last candidate page."""
import hashlib
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import citation_anchors


def main():
    phrase="外键"
    original="已核对第一段关于约束的解释。"+phrase+"这段通过课堂例题说明。"
    start=original.index(phrase)
    citation={"quote":phrase,"source_fingerprint":hashlib.sha256(original.encode()).hexdigest(),
              **citation_anchors.save(original,start,start+len(phrase))}
    current="外键。"*50000
    version=hashlib.sha256(current.encode()).hexdigest()
    durations=[]
    for _ in range(9):
        then=time.perf_counter()
        result=citation_anchors.resolve(citation,current,version,49994)
        durations.append((time.perf_counter()-then)*1000)
        assert (result["state"],result["total"],len(result["candidates"]))==("review",50000,6)
        assert result["candidates"][-1]["start"]==current.rindex(phrase)
        assert all(current[x["start"]:x["end"]]==x["exact"] for x in result["candidates"])
    print(json.dumps({"code_points":len(current),"identical_occurrences":result["total"],
                      "median_ms":round(statistics.median(durations),2),
                      "last_page_bytes":len(json.dumps(result,ensure_ascii=False).encode())}))


if __name__=="__main__":
    main()
