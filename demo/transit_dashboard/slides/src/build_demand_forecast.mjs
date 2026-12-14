import fs from 'node:fs/promises';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

// The installed presentation skill supplies Artifact Tool and its validators.
// Keep these dependencies external to the dashboard's runtime dependencies.
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const reportPath = path.resolve(process.argv[2] ?? path.join(root, '../baseline_data/weekday/demand_forecast.json'));
const finalPath = path.resolve(process.argv[3] ?? path.join(root, 'output/demand_forecast_calibration.pptx'));
const skill = process.env.PRESENTATIONS_SKILL_DIR;
const nodeModules = process.env.RUNTIME_NODE_MODULES;
const python = process.env.RUNTIME_PYTHON;
if (!skill || !nodeModules || !python) throw new Error('Set PRESENTATIONS_SKILL_DIR, RUNTIME_NODE_MODULES and RUNTIME_PYTHON to the installed presentation runtime.');
const runtimeRequire = createRequire(path.join(nodeModules, '__runtime__.cjs'));
const { Presentation, PresentationFile, FileBlob } = await import(pathToFileURL(runtimeRequire.resolve('@oai/artifact-tool')).href);
const { finalizePresentation, makeSpeakerNotesParagraphs, resolvePresentationFont, applyPresentationChartFont } =
  await import(pathToFileURL(path.join(skill, 'container_tools/artifact_tool_utils.mjs')).href);
const { defineLayoutSlot, fillLayoutSlot, addSlideNumber } =
  await import(pathToFileURL(path.join(skill, 'container_tools/native_layout_slots.mjs')).href);

const report = JSON.parse(await fs.readFile(reportPath, 'utf8'));
if (report.status !== 'ready' || report.validation.status !== 'ready') throw new Error('A completed forecast report with chronological validation is required.');
const C = { bg:'#F9FBFA', ink:'#17363C', muted:'#566C71', teal:'#147D88', amber:'#AC682C', line:'#D1DEDC', pale:'#E5F0EE', white:'#FFFFFF' };
const font = resolvePresentationFont();
const fontPolicy = { basis:'default' };
const p = Presentation.create({slideSize:{width:1280,height:720}});
const master = p.masters.add('Calibration body');
master.background.fill = C.bg;
addSlideNumber(master, { position:{left:1185,top:668,width:35,height:22}, style:{typeface:font,fontSize:'11pt',color:C.muted,alignment:'right'} });
const layout = p.layouts.add('Calibration evidence');
layout.setParentLayoutId(master.id);
const titleSlot = defineLayoutSlot(layout,{name:'Title',type:'title',index:0,position:{left:64,top:46,width:1152,height:58},style:{typeface:font,fontSize:'32pt',bold:true,color:C.ink,insets:0}});
const subSlot = defineLayoutSlot(layout,{name:'Subtitle',type:'subtitle',index:1,position:{left:64,top:111,width:1152,height:58},style:{typeface:font,fontSize:'18pt',color:C.muted,insets:0}});
const footSlot = defineLayoutSlot(layout,{name:'Source footnote',type:'body',index:2,position:{left:64,top:665,width:1090,height:28},style:{typeface:font,fontSize:'10.5pt',italic:true,color:C.muted,insets:0}});

function text(s,name,value,x,y,w,h,size=20,color=C.ink,bold=false) {
  const q=s.shapes.add({name,geometry:'textbox',position:{left:x,top:y,width:w,height:h},fill:'none',line:{fill:'none',width:0}});
  q.text=value; q.text.style={typeface:font,fontSize:`${size}pt`,color,bold,insets:0,verticalAlignment:'top'}; return q;
}
function rect(s,name,x,y,w,h,color) { return s.shapes.add({name,geometry:'rect',position:{left:x,top:y,width:w,height:h},fill:color,line:{fill:'none',width:0}}); }
function body(title,subtitle,footnote) {
  const s=p.slides.add({layoutId:layout.id}); s.background.fill=C.bg;
  fillLayoutSlot(s,titleSlot,title); fillLayoutSlot(s,subSlot,subtitle); fillLayoutSlot(s,footSlot,footnote); return s;
}
function notes(s,cues,sources=[]) { s.speakerNotes.text=makeSpeakerNotesParagraphs({cues,sources:[...sources,`Forecast report: ${reportPath}`,`Implementation: demo/transit_dashboard/demand_forecast.py, model ${report.model.version}`]}); }
function num(v,d=1) { return Number(v).toFixed(d); }
function dateLabel(s) { return new Date(`${s}T12:00:00Z`).toLocaleDateString('en-US',{month:'short',day:'numeric',timeZone:'UTC'}); }
function chart(s,type,config) {
  const q=s.charts.add(type,{...config,chartFill:'none',plotAreaFill:'none',chartLine:{fill:'none',width:0},plotAreaLine:{fill:'none',width:0}});
  applyPresentationChartFont(q,{fontFamily:font}); return q;
}
function metricTable(s,x,y,w,rows) {
  const t=s.tables.add({rows:rows.length,columns:3,left:x,top:y,width:w,height:rows.length*53,columnWidths:[w*.36,w*.29,w*.35],values:rows});
  t.borders.assign({fill:C.line,width:1,style:'solid'});
  for(let r=0;r<rows.length;r++) for(let c=0;c<3;c++) {
    const cell=t.getCell(r,c); cell.fill=r===0?C.ink:(r%2?C.white:C.pale);
    cell.text.style={typeface:font,fontSize:'15.5pt',color:r===0?C.white:C.ink,bold:r===0,alignment:c===0?'left':'right',verticalAlignment:'middle'};
  }
  return t;
}
const tr=report.training, val=report.validation, m=val.metrics.model, b=val.metrics.baseline;
const active=report.forecast.filter(r=>r.active);
const source='Source: Ecolane reservation and trip data, July 2022 to June 2023, mapped study cohort';

// A technical addendum uses a simple title page to match its role in a research deck.
{
  const s=p.slides.add(); s.background.fill=C.ink;
  text(s,'Section','TRANSIT DASHBOARD CALIBRATION',72,84,1100,32,16,'#A7D0CF',true);
  text(s,'Title','Predicting demand\nfor later service days',72,202,1110,180,44,C.white,true);
  text(s,'Subtitle','One year of historical requests, chronological validation,\nand a separate forecast for the next week',76,430,1070,85,23,'#D4E5E3');
  text(s,'Date','December 12, 2026',76,619,700,30,15,'#A7D0CF').text.style={typeface:font,fontSize:'15pt',color:'#A7D0CF',italic:true,insets:0};
  notes(s,['This addendum introduces the forecasting layer alongside the existing supply and passenger-patience calibration. The worked example uses the historical source calendar, so its prediction dates are in July 2023.','Keep the distinction between request volume prediction and simulator service performance clear.']);
}
{
  const s=body('Train on history before predicting later days','A 365-day lookback fits weekday effects, trend and annual seasonality',source);
  text(s,'Panel heading','Daily target',64,207,505,38,23,C.ink,true);
  text(s,'Demand definition','Recorded weekday attempts across all trip statuses, after road and six-seat capacity filters',64,258,490,106,21);
  text(s,'Coverage',`${tr.observed_days} observed weekdays\n${tr.first_observed_date} to ${tr.last_observed_date}`,64,376,505,72,21,C.teal,true);
  text(s,'Coverage qualification','Missing dates stay missing. Source-present zero days remain in the fit. Weekends are outside this study.',64,489,490,105,18,C.muted);
  text(s,'Panel heading','Calendar regression',632,207,584,38,23,C.ink,true);
  text(s,'Model components','Weekday level + linear trend\n+ annual sine and cosine',632,260,584,82,23,C.teal,true);
  text(s,'Regularization','A fixed ridge penalty shrinks trend and seasonality. Predictions are nonnegative expected counts.',632,367,570,90,19);
  text(s,'Baseline definition','Benchmark: the earlier historical mean for the same weekday.',632,491,570,72,19);
  notes(s,[`Final fit window: ${tr.window_start} to ${tr.window_end}, ${tr.observed_days} source-present observations. Active weekdays: ${report.active_weekdays.join(', ')}.`, 'The model fixes its features and ridge penalty before holdout evaluation. Trend activates with at least 56 calendar days and 28 observations. Annual harmonic terms require at least 270 calendar days and 120 observations.', report.model.target_scope, 'The published weekday study forecasts all recorded attempts, including completed, canceled and no-show records. Rebooked attempts can be distinct records. Counts are neither passengers nor a census of latent demand.'],['Mapped all-attempts weekday demand audit in baseline_data/weekday/data_audit.json']);
}
{
  const improves=m.mae<b.mae;
  const s=body('Validate on later dates held out from fitting',`${dateLabel(val.start_date)} to ${dateLabel(val.end_date)}, 2023: ${val.observed_days} observed weekdays held out`,source);
  text(s,'Panel heading','Daily requests in the holdout',64,202,740,32,21,C.ink,true);
  const rows=val.predictions;
  chart(s,'line',{position:{left:56,top:251,width:758,height:339},categories:rows.map(r=>dateLabel(r.date)),series:[
    {name:'Observed',values:rows.map(r=>r.actual_requests),smooth:false,line:{fill:C.ink,width:3,style:'solid'},marker:{symbol:'circle',size:4,fill:C.ink}},
    {name:'Prediction',values:rows.map(r=>r.predicted_requests),smooth:false,line:{fill:C.teal,width:3,style:'solid'},marker:{symbol:'none'}},
  ],lineOptions:{smooth:false},hasLegend:true,legend:{position:'top',overlay:false,textStyle:{fontSize:'13pt',fill:C.ink}},xAxis:{textStyle:{fontSize:'10pt',fill:C.muted}},yAxis:{min:0,textStyle:{fontSize:'12pt',fill:C.muted},majorGridlines:{fill:C.line,width:1,style:'solid'}}});
  text(s,'Panel heading','Error on the same dates',852,202,364,34,21,C.ink,true);
  metricTable(s,852,254,364,[['Metric','Model','Baseline'],['MAE',num(m.mae),num(b.mae)],['RMSE',num(m.rmse),num(b.rmse)],['WAPE',`${num(m.wape_pct)}%`,`${num(b.wape_pct)}%`]]);
  text(s,'Error units','MAE and RMSE: requests per day',852,478,364,24,13,C.muted);
  text(s,'Validation interpretation',improves?`MAE is ${num(100*(1-m.mae/b.mae))}% lower than the weekday-mean benchmark.`:'This holdout does not show lower MAE than the weekday-mean benchmark.',852,522,364,79,18,improves?C.teal:C.amber,true);
  text(s,'Validation scope',`Fit ends ${val.training.last_observed_date}. Available history is shorter than a full year before this holdout.`,64,610,1150,35,14,C.muted);
  notes(s,[`Holdout fit uses only dates before ${val.start_date}. Training observations: ${val.training.observed_days}, from ${val.training.first_observed_date} to ${val.training.last_observed_date}. The final forecast is refit separately.`, 'The source covers one year in total. A full year of training plus an independent later validation year is unavailable. The held-out month never enters its fitted model or weekday benchmark.', 'MAE and RMSE are requests per observed day. WAPE is the sum of absolute errors divided by the sum of observed requests. These errors evaluate volume only.'],['Validation predictions and metrics in forecast report, validation.predictions and validation.metrics']);
}
{
  const s=body('Refit the year and forecast the next service week',`${active[0].date} to ${active.at(-1).date}: expected weekday requests after the source period`,source);
  text(s,'Panel heading','Predicted daily request volume',64,205,735,33,21,C.ink,true);
  chart(s,'bar',{position:{left:58,top:267,width:743,height:338},categories:active.map(r=>`${r.weekday_name.slice(0,3)} ${dateLabel(r.date)}`),series:[{name:'Predicted requests',values:active.map(r=>r.predicted_requests),fill:C.teal,valuesFormatCode:'0.0'}],barOptions:{direction:'column',grouping:'clustered',gapWidth:90},hasLegend:false,dataLabels:{showValue:true,position:'outEnd',numberFormatCode:'0.0',numberFormatSourceLinked:false,textStyle:{fontSize:'15pt',fill:C.ink}},xAxis:{textStyle:{fontSize:'12pt',fill:C.muted}},yAxis:{min:0,textStyle:{fontSize:'12pt',fill:C.muted},majorGridlines:{fill:C.line,width:1,style:'solid'}}});
  text(s,'Panel heading','Use in calibration',852,205,364,34,21,C.ink,true);
  text(s,'Calibration use','Inspect the daily volume forecast beside the historical demand audit and service calibration.',852,265,364,110,20);
  text(s,'Scope limit','The dashboard reports expected counts. Request sampling and simulator calibration remain separate steps.',852,408,364,111,18,C.muted);
  text(s,'Forecast limitation','July 4 holiday effects, weather and service changes are unmodeled. One annual cycle limits seasonal evidence.',852,541,364,100,16,C.amber);
  notes(s,[`Production refit uses ${tr.observed_days} observations through ${tr.last_observed_date}, then predicts the seven calendar days beginning ${report.forecast_start}.`, 'The weekend output is explicitly excluded by the weekday study design. It does not establish zero true weekend demand.', 'The forecast does not promote or certify a native simulator calibration and does not change trip generation automatically. Daily counts need a separately specified OD/time sampling process before they become simulation events.', 'Forecast dates follow the 2022–2023 source period, not the current date. Accuracy after June 2023 cannot be checked without later observed data.'],['Forecast report, training and forecast fields']);
}

const build=path.join(root,'.build');
await fs.mkdir(build,{recursive:true}); await fs.mkdir(path.dirname(finalPath),{recursive:true});
await fs.writeFile(path.join(build,'forecast_input.json'),JSON.stringify(report,null,2)+'\n');
const candidatePath=path.join(build,'candidate.pptx');
await (await PresentationFile.exportPptx(p)).save(candidatePath);
const priorStaging=new Set((await fs.readdir(root)).filter(name=>name.startsWith('.chart-data-')));
const final=await finalizePresentation({workspaceDir:root,candidatePath,finalPath,pythonExecutable:python,
  integrityValidatorPath:path.join(skill,'container_tools/inspect_presentation_package_integrity.py'),
  layoutValidatorPath:path.join(skill,'container_tools/inspect_presentation_layout_geometry.py'),
  layoutArgs:['--expected-slide-size-emu','12192000,6858000','--validate-bullet-geometry','--cover-role','cover','--require-native-table-slide','3'],
  requestedContentSlideCount:3,requiredNativeChartOwnerSlides:[3,4],requiredNativeTableOwnerSlides:[3],fontPolicy,
  materializeLiteralChartWorkbooks:true,
  chartSources:{'ppt/slides/charts/chart1.xml':`${reportPath}: validation.predictions. Requests per observed holdout day.`, 'ppt/slides/charts/chart2.xml':`${reportPath}: forecast active weekday predictions. Expected requests, not observed demand.`},
  verifyArtifactToolImport:true,receiptPath:path.join(build,`${path.basename(finalPath)}.validation.json`)});
const saved=await PresentationFile.importPptx(await FileBlob.load(finalPath));
for(let i=0;i<saved.slides.items.length;i++) {
  const slide=saved.slides.getItem(i), stem=`slide-${String(i+1).padStart(2,'0')}`;
  const png=await saved.export({slide,format:'png',scale:1});
  await fs.writeFile(path.join(build,`${stem}.png`),new Uint8Array(await png.arrayBuffer()));
  const layoutJson=await slide.export({format:'layout'});
  await fs.writeFile(path.join(build,`${stem}.layout.json`),await layoutJson.text());
}
// Preserve this build's validator intermediates inside the private build folder.
for(const entry of await fs.readdir(root,{withFileTypes:true})) {
  if(entry.isDirectory() && entry.name.startsWith('.chart-data-') && !priorStaging.has(entry.name)) {
    const from=await fs.realpath(path.join(root,entry.name)), to=path.resolve(build,entry.name);
    if(path.dirname(from)!==root || path.dirname(to)!==build) throw new Error('Unexpected staging directory');
    await fs.rename(from,to);
  }
}
console.log(JSON.stringify({finalPath,sha256:final.finalSha256,renderDirectory:build},null,2));
