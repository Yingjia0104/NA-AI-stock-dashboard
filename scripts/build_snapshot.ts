import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { calculateSnapshot, type NormalizedInput, type SectorWeights } from '../lib/snapshot';

const date=process.argv[2];
if(!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) throw new Error('Pass the trading date YYYY-MM-DD');
const source=JSON.parse(readFileSync(`data/normalized/massive/${date}.json`,'utf8')) as NormalizedInput;
if(source.asOf!==date || source.source!=='Massive')throw new Error('Unexpected snapshot source or date');
const weights=JSON.parse(execFileSync('python3',['scripts/sector_weights.py',date],{encoding:'utf8',maxBuffer:8*1024*1024})) as SectorWeights;
const result=calculateSnapshot(source,weights);
mkdirSync('data/calculated/massive',{recursive:true});
const output=JSON.stringify(result);
writeFileSync(`data/calculated/massive/${date}.json`,output);
writeFileSync('data/snapshot.json',output);
console.log(`Built Massive static snapshot for ${date}`);
