"""Expand a downloaded Web Annotation using PyLD and the official W3C JSON-LD context."""
import argparse
import json
from pathlib import Path
from urllib.request import urlopen

from pyld import jsonld


def check(path,context_file=None):
    canonical="http://www.w3.org/ns/anno.jsonld"
    if context_file:
        context=json.loads(context_file.read_text(encoding="utf-8"))
    else:
        with urlopen("https://www.w3.org/ns/anno.jsonld",timeout=10) as response:
            context=json.load(response)
    def loader(url,_options=None):
        if url!=canonical:
            raise ValueError("文件使用了非预期的 JSON-LD 上下文")
        return {"contextUrl":None,"documentUrl":url,"document":context,"contentType":"application/ld+json"}
    source=json.loads(path.read_text(encoding="utf-8"))
    expanded=jsonld.expand(source,options={"documentLoader":loader})[0]
    activity="http://www.w3.org/ns/activitystreams#";annotation="http://www.w3.org/ns/oa#"
    assert activity+"OrderedCollection" in expanded["@type"]
    first=expanded[activity+"first"][0]
    assert activity+"OrderedCollectionPage" in first["@type"] and first[activity+"partOf"][0]["@id"]==expanded["@id"]
    members=first[activity+"items"][0]["@list"]
    assert len(members)==source["total"] and members
    positions=0
    for member in members:
        assert annotation+"Annotation" in member["@type"]
        target=member[annotation+"hasTarget"][0]
        assert target[annotation+"hasSource"][0]["@id"].startswith(("ni:///sha-256;","urn:studyvault:"))
        selectors={s["@type"][0]:s for s in target[annotation+"hasSelector"]}
        assert selectors[annotation+"TextQuoteSelector"][annotation+"exact"][0]["@value"]
        pos=selectors.get(annotation+"TextPositionSelector")
        if pos:
            assert int(pos[annotation+"end"][0]["@value"])>int(pos[annotation+"start"][0]["@value"])
            positions+=1
    quads=jsonld.to_rdf([expanded],options={"format":"application/n-quads"})
    print(json.dumps({"annotations":len(members),"position_selectors":positions,"rdf_statements":len(quads.splitlines())}))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("input",type=Path)
    parser.add_argument("--context-file",type=Path,help="使用已下载的 W3C anno.jsonld 上下文进行离线验证")
    args=parser.parse_args();check(args.input,args.context_file)
