"""Single-action temporary K70 runs. No pairing, signing, installation or flash."""
import sys,os,re,json,time,subprocess,hashlib,plistlib
from pathlib import Path
sys.path.insert(0,'tools')
import k70_round2_trial as t
import follow_safe
from k70_round2_trial import (ROOT,REPORT,FASTBOOT,BASELINE_PATH,now,locked_main,once,output,load,sha,
    attached,require,selected_route,target,snapshot,read_fastboot_vars,verify_fastboot_vars,RouteError)
from prelink_phone import fileset_ids
from transport import usb_devices
from k70_diag_policy import needs_health, check_trial
B=Path(__file__).resolve().parent
def ports():
    # A transient child disappearing from ioreg invalidates that entire
    # snapshot. Retry only the read. Never repeat a device command.
    for attempt in range(3):
        try:
            raw=subprocess.check_output(['/usr/sbin/ioreg','-a','-r','-c','IOUSBHostDevice','-l','-w0'],
                                        timeout=6,stderr=subprocess.PIPE)
            return list(usb_devices(plistlib.loads(raw)))
        except subprocess.CalledProcessError as exc:
            if attempt==2 or exc.returncode!=1 or exc.stderr.strip()!=b"ioreg: error: can't obtain child.":raise
            print('discarding incomplete USB inventory, retrying read only',attempt+1,flush=True)
            time.sleep(.65)
def port_hash(item):
    require(item.get('locationID'),'missing physical port')
    return hashlib.sha256(str(item['locationID']).encode()).hexdigest()
def at_port(unit):
    return [item for item in ports() if item['IORegistryEntryID']==unit.entry]
def physical(unit):
    item,=at_port(unit)
    return port_hash(item)
def prior_cdc():
    item,=[v for v in ports() if v.get('idVendor')==0x1209 and v.get('idProduct')==1 and v.get('USB Serial Number')=='K70DBG004']
    return port_hash(item)
def bound_loader():
    # Bound enumeration only. Do not repeat a reboot or image command.
    for n in range(3):
        try:return attached('fastboot')
        except RouteError as e:
            if str(e)!='USB_QUERY_FAILED' or n==2:raise
            print('retry USB lookup only',n+1,flush=True)
            time.sleep(.65)
def boot(tag,role,build,ref):
    diagnostic = needs_health(role) or needs_health(build.get('variant', ''))
    if diagnostic:
        from k70_diag import after_boot
        uid = check_trial(role, build, load(B / (role + '-proof.json')))
        health_path = B / (tag + '-usb-health.json')
        require(not health_path.exists(), 'diagnostic receipt already exists')
    image=ROOT/build['file']
    before=snapshot(75)
    require(100<=before['battery_temp_deci_c']<380,'wait for cool battery')
    require(before['identity']['boot_id_sha256']==ref['identity']['boot_id_sha256'],'changed Android session')
    ph=physical(attached('adb'))
    require(ph==load(B/'port.json')['digest'],'USB path changed')
    once(output(tag,'before.json'),before)
    def request(run,serial):
        require(attached('adb') is not None and physical(attached('adb'))==ph,'Android changed')
        try:run(['exec-out','su -c "reboot bootloader"'],12)
        except (OSError,RouteError,subprocess.TimeoutExpired):pass
        return dict(state='REQUESTED')
    requested=now()
    once(B/('boot-request-'+tag+'.json'),dict(tag=tag,role=role,at=requested,phase='before selected route'))
    selected_route(target(),read=request,allow_fastboot=False)
    end=time.monotonic()+48
    while time.monotonic()<end and not bound_loader():time.sleep(.5)
    state=send_once(tag,role,build,before,ph,requested)
    if diagnostic:
        after_boot(role, uid, health_path)
    return state
def send_once(tag,role,build,before,ph,requested):
    image=ROOT/build['file']
    require(not (B/('attempt-'+tag+'.json')).exists() and not output(tag,'boot.json').exists(),'image submission already recorded')
    fb=bound_loader()
    require(fb is not None,'bound bootloader missing')
    try:
        info=read_fastboot_vars(fb.serial)
        verify_fastboot_vars(info,build['bytes'],load(BASELINE_PATH))
        require(physical(fb)==ph and fb==bound_loader() and sha(image)==build['sha256'],'boot target changed')
    except Exception:
        if fb==bound_loader() and physical(fb)==ph:subprocess.run([FASTBOOT,'-s',fb.serial,'reboot'],capture_output=True,timeout=15)
        raise
    once(B/('attempt-'+tag+'.json'),dict(tag=tag,requested=requested,role=role))
    r=subprocess.run([FASTBOOT,'-s',fb.serial,'boot',str(image)],capture_output=True,timeout=60)
    txt=(r.stdout+r.stderr).decode(errors='replace').replace(fb.serial,'[redacted]')
    accepted=r.returncode==0 and txt.count('OKAY')==2 and 'Booting' in txt and 'Writing' not in txt
    once(output(tag,'boot.json'),dict(tag=tag,requested_bootloader_at=requested,accepted_at=now(),build_report=f"full-{build['variant']}-build.json",
          image_sha256=build['sha256'],image_file=build['file'],kernel_args=build['kernel_args'],getvar=info,fastboot_log=txt,
          fastboot_exit=r.returncode,command_accepted=accepted,flash=False,partition_writes=0))
    require(accepted,'temporary boot was not accepted')
    print('temporary boot accepted',tag,flush=True)
    return before
def read_return(tag,limit=165):
    # Retry only a failed USB enumeration during the read-only rebound
    # census. No boot command, transport change, or identity retry.
    until=time.monotonic()+limit
    for n in range(3):
        left=int(until-time.monotonic())
        require(left>0,'Android return time expired')
        try:return snapshot(left)
        except RouteError as exc:
            if str(exc)!='USB_QUERY_FAILED':raise
            once(B/(tag+'-inventory-'+str(n)+'.json'),dict(stamp=now(),phase='after',error=str(exc)))
            print('post-return USB inventory failure',n,flush=True)
            if n==2:raise
            time.sleep(1)
    raise RuntimeError('incomplete return check')
def finish(tag,before,role,text,args=None):
    log=output(tag,'xnu-dmesg.log')
    row=t.parse(text,tag,args or '')
    events=[json.loads(v)[3] for v in output(tag,'time.jsonl').read_text().splitlines()]
    row.update(tag=tag,captured_at=now(),log_sha256=sha(log),image_sha256=load(output(tag,'boot.json'))['image_sha256'],
        args_seen=args in text if args else None,cdc_gaps=events.count('gap'),safety_events=[x for x in events if x.startswith('safety:')])
    row['safety_stop']=bool(row['safety_events'] or row['apfs'].get('dirty') or row['apfs'].get('fs_error')
        or row['panic_seen'] or row['forced_watchdog_reset'] or row['image4_demand'] or
        re.search(r'SMMU fault|reloading after unclean unmount|reason=usb_d6_',text,re.I))
    if role=='check':
        row['d6']={'loader':re.findall(r'\[k70-d6\] [^\r\n]{1,130}',text),
            'timer_triggered':'reason=watchdog_graceful' in text and 'await_timer' in events and 'clean_reboot' not in events,
            'loaded':'[k70-d6] mode=1 xdci=0x0 mux=0x0 size=0x2650 ram=1 timed=1' in text and
                     '[k70-d6] metaclasses kr=0x0 subclass=0x2650 check_only=1' in text}
        row['receipt']=[line.split('[k70-d6rec] ',1)[1][:220] for line in text.splitlines() if '[k70-d6rec] ' in line]
    returning=role!='live' or row['safety_stop'] or row['apfs'].get('halt')
    if returning:
        shot=read_return(tag)
        once(output(tag,'after.json'),shot)
        require(shot['identity']['boot_id_sha256']!=before['identity']['boot_id_sha256'],'no new boot')
        row['protected']=True
    else:row['running']=True
    once(output(tag,'summary.json'),row)
    print(tag,row.get('d6',{}),row['apfs'],'safety_stop',row['safety_stop'],flush=True)
    require(not row['safety_stop'] and (row['apfs']['closed'] if returning else row['apfs'].get('mount')),'review storage')
    if role=='check':require(row['d6']['timer_triggered'] and row['d6']['loaded'],'review preflight')
    return 0

