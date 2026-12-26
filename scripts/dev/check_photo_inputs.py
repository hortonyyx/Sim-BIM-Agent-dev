"""Inspect every prepared input page with pixel-only routing and optional external labels."""
import argparse
import csv
import json
from pathlib import Path
import sys

from PIL import Image, ImageDraw


def inspect(prepared, output, labels=None):
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'src/agent/decl/engine'))
    from reading_photos import classify
    rows=[]
    for case in sorted(prepared.glob('*')):
        pack=case/'pack/pack.json'
        if not pack.is_file():continue
        pk=json.loads(pack.read_bytes())
        for doc in pk.get('inputs',[]):
            for name in doc.get('files',[]):
                if not name.startswith('raw/images/'):continue
                path=case/'pack'/name
                if not path.is_file():path=Path(pk.get('image_sources',{}).get(Path(name).name,doc['path']))
                label=Path(doc['path']).name
                with Image.open(path) as im:
                    result=classify(im)
                identity=case.name+'/'+label+'/'+Path(name).name
                row=dict(id=identity,case=case.name,file=label,page=Path(name).name,path=str(path.resolve()),**result)
                if labels is not None:
                    expected=labels.get(identity)
                    row.update(expected=expected,correct=result['kind']==expected if expected else None)
                rows.append(row)
    output.mkdir(parents=True,exist_ok=True)
    (output/'inventory.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf8',newline='\n')
    with (output/'inventory.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    for start in range(0,len(rows),20):
        canvas=Image.new('RGB',(1500,1350),'#eeeeee');draw=ImageDraw.Draw(canvas)
        for i,row in enumerate(rows[start:start+20]):
            x=i%4*375;y=i//4*270
            with Image.open(row['path']) as im:
                im=im.convert('RGB');im.thumbnail((365,220));canvas.paste(im,(x+(375-im.width)//2,y+40))
            draw.text((x+5,y+3),f'{start+i+1:03d} {row["case"]} {row["file"]}',fill='black')
            draw.text((x+5,y+20),row['kind']+' H='+str(row['entropy']),fill='black')
        canvas.save(output/f'sheet-{start//20+1:02d}.jpg',quality=90)
    result=dict(cases=len({r['case']for r in rows}),pages=len(rows),photos=sum(r['kind']=='photo'for r in rows),
                errors=[r['id']for r in rows if r.get('correct') is False],
                unlabelled=[r['id']for r in rows if labels is not None and r.get('expected') is None])
    (output/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8',newline='\n')
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepared',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--labels',type=Path)
    args=parser.parse_args()
    labels=json.loads(args.labels.read_bytes())if args.labels else None
    print(json.dumps(inspect(args.prepared.resolve(),args.output.resolve(),labels),ensure_ascii=False))


if __name__=='__main__':main()
