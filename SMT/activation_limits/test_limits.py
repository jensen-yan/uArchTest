"""Negative tests on real archived processes; no native execution."""
import copy
import gzip
import json
from pathlib import Path
import unittest

from analyze import audit, boundaries, summarize
from plan import POINTS
from quality import reject
from verify import verify_text


ROOT = Path(__file__).resolve().parent


def load(dirname):
    folder = ROOT/dirname
    host = json.loads((folder/"host.json").read_text())
    with gzip.open(folder/"samples.jsonl.gz","rt") as src:
        rows = [json.loads(line) for line in src]
    return host, rows


class TestLimits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.host,cls.rows = load("data")
        cls.valid = [r for r in cls.rows if not r["reject"]]

    def test_replay(self):
        info, valid = audit(self.host,self.rows)
        self.assertEqual(valid,self.valid)
        self.assertEqual(info["phases"],3*len(valid))
        curve, detail, triples = summarize(valid)
        total = sum(map(len,POINTS.values()))
        self.assertEqual((len(curve),len(detail),len(triples)),(2*total,12*total,2*total))
        self.assertTrue(all(row["count"]==self.host["reps"] for row in detail))
        self.assertTrue(all(row["count"]==6*self.host["reps"] for row in curve))
        self.assertTrue(all(row["triples"]==2*self.host["reps"] for row in triples))

    def test_missing_or_wrong_reverse(self):
        i = self.rows.index(self.valid[0])
        with self.assertRaises(ValueError):
            audit(self.host,self.rows[:i]+self.rows[i+1:])
        modified = list(self.rows)
        modified[i] = dict(modified[i],seed=modified[i]["seed"]+1)
        with self.assertRaises(ValueError):
            audit(self.host,modified)

    def test_changed_kernel(self):
        r = copy.deepcopy(self.valid[0])
        r["sample"]["phases"][2]["target"]["kind"] = "bad"
        with self.assertRaises(ValueError):
            reject(r)
        with gzip.open(ROOT/"data/objdump.txt.gz","rt") as src:
            text = src.read()
        offset = text.index("4c 89 8a 90 00 00 00",text.index("<probe_st8_30>:"))
        with self.assertRaises(ValueError):
            verify_text(text[:offset]+"cc"+text[offset+2:])

    def test_peer_and_pmu(self):
        original = next(r for r in self.valid if r["order"]=="SAS")
        for phase,key,v,reason in ((0,"peer_busy_ns",1,"sibling_not_idle"),
                                   (0,"peer_busy_ticks",1,"sibling_not_idle"),
                                   (0,"after.state","R","peer_sleep"),
                                   (1,"after.state","S","peer_active"),
                                   (1,"after.cpu_ns",0,"peer_time"),
                                   (1,"target.faults",1,"target_switch_or_fault"),
                                   (1,"woke",0,"futex"),(2,"target.running",0,"pmu"),
                                   (2,"target.insns",1,"instructions")):
            with self.subTest(phase=phase,key=key):
                row = copy.deepcopy(original)
                obj = row["sample"]["phases"][phase]
                path = key.split(".")
                for k in path[:-1]:
                    obj = obj[k]
                obj[path[-1]] = v
                self.assertIn(reason,reject(row))

    def test_no_cut_from_mixed_or_sparse(self):
        def edge(data):
            return boundaries([dict(kind="a",n=n,mode="S",high=h,count=2,ns=130+50*h)
                               for n,h in data],[])[0]["clean_cut"]
        self.assertEqual(edge([(4,0),(5,2)]),5)
        for obs in ([(4,0),(5,1),(6,2)],[(4,0),(6,2)],[(4,2),(5,0)],[(4,0)]):
            self.assertEqual(edge(obs),"")

    def test_state_labels(self):
        from state_analysis import summarize as state_summary
        _, rows = load("state_data")
        valid = next(r for r in rows if not r["reject"])
        valid["sample"]["applied"] = "!!"
        with self.assertRaises(ValueError):
            state_summary([valid])

    def test_dose_labels_and_gate(self):
        import dose
        import dose_analysis
        with gzip.open(ROOT/"dose_data/objdump.txt.gz","rt") as src:
            text = src.read()
        self.assertEqual(dose.check_text(text),sum(map(len,dose.POINTS.values())))
        for needle,replacement in (("<active_t0_fn>","<wrong_gate>"),
                                   ("%k4,%k4,%k4","%k0,%k0,%k4"),
                                   ("%edi,%zmm31","%edi,%zmm30")):
            with self.subTest(needle=needle):
                with self.assertRaises(ValueError):
                    dose.check_text(text.replace(needle,replacement))
        with gzip.open(ROOT/"dose_data/samples.jsonl.gz","rt") as src:
            r = next(json.loads(s) for s in src if not json.loads(s)["reject"])
        dose_analysis.check_labels(r)
        r["sample"]["applied"] = "X"*18
        with self.assertRaises(ValueError):
            dose_analysis.check_labels(r)

    def test_dose_vote_tie(self):
        from dose_analysis import edges
        table = [dict(kind="fp",mode="S",t0="X00",t1="X00",count=4,high=h,n=n,ns=t)
                 for n,h,t in [(57,0,133),(58,2,184),(59,4,235)]]
        row, = edges(table)
        self.assertEqual((row["clean_cut"],row["majority_cut"],row["median_cut"]),("","",59))

    def test_prefix_sweep(self):
        import phase
        from phase_analysis import summarize as phase_summary
        rows = []
        for order,total,code,name in phase.schedule():
            p = int(name[1])
            distance = total-p
            body = phase.expected(name,total)
            lea = bytes.fromhex(phase.LEA[name[0]])
            self.assertEqual(body[:p*len(lea)+3],lea*p+bytes.fromhex("488b3f"))
            op = bytes.fromhex(phase.verify.OPCODES[name[2:]])
            self.assertEqual(body.count(op),distance)
            phases = []
            for mode in order:
                edge = phase.prediction(name[2:],mode,code[:3],code[3:6],p)
                ns = 135 if distance<edge else 235
                phases.append(dict(target=dict(start_ns=1,end_ns=1+32768*ns,
                                               cycles=100,fp=0,int=0,dram=65536)))
            rows.append(dict(kind=name,n=total,group=code,order=order,cpu=96,peer_cpu=288,
                             sample=dict(phases=phases,applied=code,pmu="reg")))
        tables = phase_summary(rows)
        self.assertEqual(len(tables["edges"]),99+17*6)
        for row in tables["edges"]:
            self.assertEqual(row["clean_cut"],row["predicted"])
            self.assertEqual(row["residue"],5)
        self.assertFalse(any(r["disagree"] for r in tables["curves"]))
        for score in tables["prediction"]:
            if score["model"]=="group":
                self.assertEqual(score["disagreements"],0)
        self.assertTrue(any(r["disagreements"] for r in tables["prediction"] if r["model"]=="fixed"))
        rows[0]["group"] = rows[0]["sample"]["applied"] = "N00N00"+rows[0]["group"][6:]
        with self.assertRaises(ValueError):
            phase_summary(rows)

    def test_corrupted_prefix_and_initialization(self):
        import phase
        with gzip.open(ROOT/"phase_data/objdump.txt.gz","rt") as src:
            text = src.read()
        start = text.index("<probe_q5mask_20>:")
        self.assertEqual(phase.check_text(text),sum(map(len,phase.POINTS.values())))
        for instruction in ("4d 8d 90 01 00 00 00","c4 c1 78 92 c8"):
            with self.subTest(instruction=instruction):
                i = text.index(instruction,start)
                with self.assertRaises(ValueError):
                    phase.check_text(text[:i]+"cc"+text[i+2:])

    def test_followup_models(self):
        import prefix
        import prefix_analysis
        rows = []
        for order,total,code,name in prefix.schedule():
            p = int(name[1])
            n = total-p
            body = prefix.expected(name,total)
            self.assertEqual(body[4*p:4*p+3],bytes.fromhex("488b3f"))
            if name[0]!="p":
                alt,j = prefix.SLOTS[name[0]]
                self.assertEqual(body[4*j:4*j+4],bytes.fromhex(prefix.ALTERNATIVES[alt][1]))
            phases = []
            for mode in order:
                # This synthetic outcome tests the scorer independently
                # of the actual hardware's response.
                cut = prefix.models(name,mode,code[:6])["five_gpr"]
                ns = 135 if n<cut else 235
                phases.append(dict(target=dict(start_ns=1,end_ns=1+32768*ns,
                                               cycles=100,fp=0,int=0,dram=65536)))
            rows.append(dict(kind=name,n=total,group=code,order=order,cpu=96,peer_cpu=288,
                             sample=dict(phases=phases,applied=code,pmu="reg")))
        tables = prefix_analysis.summarize(rows)
        self.assertEqual(len(tables["edges"]),(7+8)*4+17)
        self.assertEqual(len(tables["curves"]),len(rows))
        self.assertTrue(all(r["clean_cut"]==r["five_gpr"] for r in tables["edges"]))
        for score in tables["prediction"]:
            if score["model"]=="five_gpr":
                self.assertEqual(score["disagreements"],0)
            elif score["test"]=="substitute":
                self.assertGreater(score["disagreements"],0)

    def test_period_positions(self):
        import period
        seen = set()
        for order,total,code,name in period.schedule():
            p,pos = period.decode(name)
            body = period.expected(name,total)
            self.assertEqual(body[4*p:4*p+3],bytes.fromhex("488b3f"))
            self.assertEqual(body.count(bytes.fromhex("0f1f4000")),int(bool(pos)))
            if pos:
                self.assertEqual(body[4*(pos-1):4*pos],bytes.fromhex("0f1f4000"))
            candidates = period.models(name,order[0])
            self.assertNotIn("count",candidates)
            seen.add((name,order,total-p))
            self.assertEqual(code,"X00X00"*3)
            self.assertIn(total-p,{c+j for c in candidates.values() for j in (-1,0)})
        self.assertEqual(len(seen),sum(map(len,period.POINTS.values())))
        for name,order,n in seen:
            for c in period.models(name,order[0]).values():
                self.assertIn((name,order,c-1),seen)
                self.assertIn((name,order,c),seen)

    def test_period_denominators(self):
        import csv
        folder = ROOT/"period_data"
        info = json.loads((folder/"audit.json").read_text())
        with (folder/"prediction.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(sum(int(r["observations"]) for r in rows if r["model"]=="fixed"),
                         2*info["accepted"])
        for test in ("long","nop"):
            self.assertEqual(len({r["observations"] for r in rows if r["test"]==test}),1)


if __name__=="__main__":
    unittest.main()
