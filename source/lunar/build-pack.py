import base64
import argparse
import hashlib
import importlib.util
import json
import struct
import zipfile
from pathlib import Path

parser=argparse.ArgumentParser(description='Build the declarative Lunar Patchwork pack from exact local originals.')
parser.add_argument('--version', choices=['3.7.17-ow','3.7.24-ow','3.8.2-ow'],default='3.7.17-ow')
parser.add_argument('--original-dir',type=Path,default=Path('work/patch-test/backup'))
parser.add_argument('--game-sha1',default='83127fc392298424f53eef71f6bdb8bb61a7a2b6')
parser.add_argument('--bootstrap-sha1',default='12ec07a090a9d071363d1884a958682cd00c7d91')
parser.add_argument('--output-dir',type=Path,default=Path('outputs'))
args=parser.parse_args()
root = Path(__file__).parent if (Path(__file__).parent/'patch_lunar.py').exists() else Path('outputs/LunarLocalPatch')
spec = importlib.util.spec_from_file_location('lunar', root/'patch_lunar.py')
lunar = importlib.util.module_from_spec(spec); spec.loader.exec_module(lunar)
game = args.original_dir/'lunar.jar'
genesis = args.original_dir/'genesis-0.1.0-SNAPSHOT-all.jar'
exe_data = (args.original_dir/'Lunar Client.exe').read_bytes()
asar_data = (args.original_dir/'app.asar').read_bytes()
jar_hash = hashlib.sha256(game.read_bytes()).hexdigest()
assert jar_hash == lunar.EXPECTED['lunar.jar']
expected={
 '3.7.17-ow':('cc33e5054e13a68b980d1496116c74e7b89d38cbcd18b6ea27c3d392609065c4','b0493c048544f465de9867d5d8cbf2dd80da75a9b4635a567b397b80741d8acc'),
 '3.7.24-ow':('506574f17a6b7aeb5a13fe5f53fc83329fa705141505dde30ec88e00aa03a9f4','e21d5ad61a3caec8e25948a52f3a0157b9e875ef6cd9a47cd1ee874a7e58f5e6'),
 '3.8.2-ow':('e4ca99d6c7f1f1f8ebc101669ecde360f8b54750cdd7544de658c98a172fd25f','ec5b57fc065305b587a1c434c8fc2cfb466fe3ff8cf94f37c8f9fe9edb09118f')
}
assert (lunar.sha(asar_data),lunar.sha(exe_data))==expected[args.version]
exe_file = 'AppData/Local/Programs/Lunar Client/Lunar Client.exe'
asar_file = 'AppData/Local/Programs/Lunar Client/resources/app.asar'
jar_file = '.lunarclient/offline/multiver/lunar.jar'
b64 = lambda x: base64.b64encode(x).decode('ascii')
def splice(kind, file, original, changed, file_hash=None, entry=None):
    edits = class_edits.pop(lunar.sha(original))
    result = bytearray(original)
    for e in reversed(edits): result[e['offset']:e['offset']+e['length']] = base64.b64decode(e['dataBase64'])
    assert result == changed and len(edits) <= 256
    op = dict(kind=kind,file=file,sha256=file_hash or lunar.sha(original),resultSha256=lunar.sha(changed),edits=edits)
    if entry: op.update(entry=entry,entrySha256=lunar.sha(original))
    return op
class_edits = {}
real_methods = lunar.ClassFile.replace_methods
def capture_methods(cf,bodies):
    # Preserve the original pool and member bytes; publish only added constants/new Code attributes.
    old = cf.original
    pool_count = struct.unpack_from('>H',old,8)[0]
    tail_start = len(old)-len(cf.tail)
    edits=[]
    if len(cf.cp)!=pool_count:
        edits.append(dict(offset=8,length=2,dataBase64=b64(struct.pack('>H',len(cf.cp)))))
        edits.append(dict(offset=tail_start,length=0,dataBase64=b64(b''.join(x for x in cf.cp[pool_count:] if x))))
    for kind,name,descriptor,attrs in cf.members:
        if kind!='method' or (name,descriptor) not in bodies: continue
        code,stack,locals_count=bodies[(name,descriptor)]
        for start,end,attr,index in attrs:
            if attr!='Code': continue
            payload=struct.pack('>HHI',stack,locals_count,len(code))+code+b'\0\0\0\0'
            edits.append(dict(offset=tail_start+start,length=end-start,dataBase64=b64(struct.pack('>HI',index,len(payload))+payload)))
    class_edits[lunar.sha(old)]=sorted(edits,key=lambda x:x['offset'])
    return real_methods(cf,bodies)
real_init=lunar.ClassFile.__init__
def capture_init(cf,data):
    real_init(cf,data); cf.original=data
lunar.ClassFile.__init__=capture_init
lunar.ClassFile.replace_methods=capture_methods
# Only a single fuse byte changes; no executable code or original executable is embedded.
sentinel=b'dL7pKGdnNz796PbbjQWNKmHXBZaB9tsX'
offset=exe_data.index(sentinel)+len(sentinel)+2+4
wire_start=offset-6
assert exe_data.count(sentinel)==1 and exe_data[wire_start:wire_start+2]==(b'\x01\x08' if args.version=='3.7.17-ow' else b'\x01\x09')
assert exe_data[wire_start+2:wire_start+10]==b'10111101'
new_exe=bytearray(exe_data);new_exe[offset]=ord('0');new_exe=bytes(new_exe)
assert exe_data[:offset]==new_exe[:offset] and exe_data[offset+1:]==new_exe[offset+1:]
fuse = dict(kind='binarySplice',file=exe_file,sha256=lunar.sha(exe_data),resultSha256=lunar.sha(new_exe),edits=[dict(offset=offset,length=1,dataBase64=b64(new_exe[offset:offset+1]))])
jar_ops = []
with zipfile.ZipFile(game) as z:
    stub = 'com/lunarclient/websocket/cosmetic/v2/CosmeticService$Stub.class'
    badge = 'com/lunarclient/websocket/badge/v1/BadgeService$Stub.class'
    for name,badge_mode in [(stub,False),(badge,True)]:
        old = z.read(name); new = lunar.patch_stub(old,badge_mode)
        jar_ops.append(splice('jarEntrySplice',jar_file,old,new,jar_hash,name))
    old = z.read(lunar.COSMETIC_MANAGER)
    new = lunar.ClassFile(old).replace_methods({(lunar.COSMETIC_PUSH_METHOD,'()V'):(b'\xb1',0,1)})
    jar_ops.append(splice('jarEntrySplice',jar_file,old,new,jar_hash,lunar.COSMETIC_MANAGER))
    old = z.read(lunar.CLOTH_MENU)
    new, edits = lunar.patch_cloth_menu(old)
    class_edits[lunar.sha(old)] = [dict(offset=o,length=n,dataBase64=b64(v)) for o,n,v in edits]
    jar_ops.append(splice('jarEntrySplice',jar_file,old,new,jar_hash,lunar.CLOTH_MENU))
    for name in ['LocalCosmetics.class','LocalCosmetics$1.class']:
        data = (root/'helper'/name).read_bytes()
        jar_ops.append(dict(kind='jarEntryAdd',file=jar_file,sha256=jar_hash,entry='local/lunar/'+name,entrySha256=lunar.sha(data),dataBase64=b64(data)))

_, members, base = lunar.asar_read(asar_data)
entries = {}
asar_files = ('dist-electron/electron/main.js','dist/assets/use-page-search-keybind.js',
              'dist/assets/main.js','dist/assets/servers2.js','dist/assets/topbar.js'
              ) if args.version=='3.8.2-ow' else (
              'dist-electron/electron/main.js','dist/assets/use-show-ad.js',
              'dist/assets/main.js','dist/assets/topbar.js')
for name in asar_files:
    m=members[name]; start=base+int(m['offset']); entries[name]=asar_data[start:start+m['size']]
pairs=[]
real_replace=lunar.replace_once
def capture(text,old,new):
    pairs.append((old,new)); return real_replace(text,old,new)
lunar.replace_once=capture
game_sha1=args.game_sha1
assert len(game_sha1)==40 and all(c in '0123456789abcdef' for c in game_sha1)
bootstrap_sha1=args.bootstrap_sha1
assert len(bootstrap_sha1)==40 and all(c in '0123456789abcdef' for c in bootstrap_sha1)
if args.version=='3.7.17-ow':
    lunar.patch_asar(asar_data,game_sha1)
elif args.version=='3.7.24-ow':
    layout='return{alert:aWe(e.alert),blogPosts:oWe(e.blogPosts,W9.getReadPosts()),serversCta:e.serversCta,servers:e.shelfServers,navItems:e.navItems,videoPromotion:e.videoPromotion,ads:e.ads,theme:`default`,carousel:e.carousel,announcements:e.announcements}'
    guard='SS=async e=>{let t=await bS(e.location);if((0,S.basename)(e.location)===`lunar.jar`){if(e.expectedHash===`'+lunar.ORIGINAL_GAME_SHA1+'`&&t===`'+game_sha1+'`)return{reason:yS.Matched};throw Error(`Local cosmetics patch: game file or version changed. Restore the patch before updating.`)}if(!t)'
    pairs=[
      (layout,'return{alert:void 0,blogPosts:[],serversCta:void 0,servers:[],navItems:[],videoPromotion:void 0,ads:[],theme:`default`,carousel:[],announcements:[]}'),
      ('SS=async e=>{let t=await bS(e.location);if(!t)',guard),
      ('fn=e=>{let t=j(e=>e.metadata.ads)','fn=e=>{return false;let t=j(e=>e.metadata.ads)'),
      ('un=e=>{let t=Bt()','un=e=>{return null;let t=Bt()'),
      ('onHighImpactRemoved:c})=>{let l=(0,R.useRef)','onHighImpactRemoved:c})=>{return null;let l=(0,R.useRef)'),
      ('hH=()=>{let{t:e}=M()','hH=()=>{return null;let{t:e}=M()'),
      ('fU=()=>{let{t:e}=M()','fU=()=>{return null;let{t:e}=M()'),
      ('u_=()=>{let{t:e}=M()','u_=()=>{return null;let{t:e}=M()'),
      ('videoPromotion:r,promotionEligible:i,t:e}),[e,n,r,t,i]','videoPromotion:r,promotionEligible:i,t:e}).filter(e=>e.type!==`external`&&e.type!==`promotion`),[e,n,r,t,i]'),
      ('CF=e=>{let{t}=O();return(0,H.jsxs)(_F,','CF=e=>{return null;let{t}=O();return(0,H.jsxs)(_F,'),
      ('uA=({notification:e})=>{let t=cA[e.type]','uA=({notification:e})=>{if(e.type===$k.Notification_NotificationType.NOTIFICATION_TYPE_PROMOTION)return null;let t=cA[e.type]')
    ]
else:
    layout='return{alert:hFe(e.alert),blogPosts:gFe(e.blogPosts,U9.getReadPosts()),serversCta:e.serversCta,servers:e.shelfServers,navItems:e.navItems,videoPromotion:e.videoPromotion,ads:e.ads,theme:`default`,carousel:e.carousel,announcements:e.announcements}'
    # Selling-only: leave nav, servers, news, carousel and announcements stock.
    pairs=[
      (layout,'return{alert:hFe(e.alert),blogPosts:gFe(e.blogPosts,U9.getReadPosts()),serversCta:e.serversCta,servers:e.shelfServers,navItems:e.navItems,videoPromotion:void 0,ads:[],theme:`default`,carousel:e.carousel,announcements:e.announcements}'),
      ('Qt=e=>{let t=Xt(),n=f(e=>e.metadata.ads)','Qt=e=>{return false;let t=Xt(),n=f(e=>e.metadata.ads)'),
      ('en=e=>{let t=f(e=>e.metadata.ads)','en=e=>{return null;let t=f(e=>e.metadata.ads)'),
      ('onHighImpactRemoved:c})=>{let[l,u]','onHighImpactRemoved:c})=>{return null;let[l,u]'),
      ('_b=()=>{let{t:e}=j(),t=O(e=>e.styngr.price)','_b=()=>{return null;let{t:e}=j(),t=O(e=>e.styngr.price)'),
      ('videoPromotion:r,promotionEligible:a,t:e}),[e,n,r,t,i,a]','videoPromotion:r,promotionEligible:a,t:e}).filter(e=>e.type!==`external`&&e.type!==`promotion`),[e,n,r,t,i,a]'),
      ('ts=e=>{let{t}=x();return(0,U.jsxs)(Yo,{onClick:e.onPremiumClick','ts=e=>{return null;let{t}=x();return(0,U.jsxs)(Yo,{onClick:e.onPremiumClick'),
      ('Kr=({notification:e})=>{let t=Ur[e.type];','Kr=({notification:e})=>{if(e.type===K.Notification_NotificationType.NOTIFICATION_TYPE_PROMOTION)return null;let t=Ur[e.type];')
    ]
if args.version!='3.8.2-ow':
    home_js, home_left, home_friends = ('B', 'su', 'UR') if args.version == '3.7.17-ow' else ('H', 'pu', 'YV')
    home_root = 'P' if args.version == '3.7.17-ow' else 'L'
    home_grid = 'children:(0,'+home_js+'.jsxs)(Ul,{children:[(0,'+home_js+'.jsxs)('+home_left+',{children:['
    home_grid_new = 'children:(0,'+home_js+'.jsxs)(Ul,{style:{gridTemplateColumns:`minmax(0, 1fr) minmax(240px, 28%)`,alignItems:`center`,gap:`24px`,maxWidth:`1200px`,marginInline:`auto`},children:[(0,'+home_js+'.jsxs)('+home_left+',{style:{gridColumn:`auto`,height:`auto`,marginRight:0},children:['
    friends_props = 'display:`flex`,flexDirection:`column`,flexShrink:0,gridColumn:`span 2`,height:`100%`,minHeight:`0`,'+('ref:a,' if args.version == '3.7.24-ow' else '')+'width:`400px`,children:['
    friends_old = '(0,'+home_js+'.jsxs)('+home_root+',{'+friends_props
    friends_new = '(0,'+home_js+'.jsxs)('+home_root+',{style:{gridColumn:`auto`,height:`min(400px, calc(100vh - 140px))`,width:`100%`},'+friends_props
    pairs += [(home_grid,home_grid_new),(friends_old,friends_new),(home_friends+',{full:r===!1}',home_friends+',{full:!1}')]
clean_ops=[fuse]; cosmetic_ops=list(jar_ops)
updater = 'M9' if args.version == '3.7.17-ow' else 'j9'
update_pairs = [
    ('async checkForUpdates(e){if(e&&(this.userInitiated=e),',
     'async checkForUpdates(e){if(!e){this.logger.info(`Automatic launcher updates disabled by Patchwork.`);return}if(e&&(this.userInitiated=e),'),
    (updater+'.autoUpdater.autoDownload=!1,'+updater+'.autoUpdater.autoRunAppAfterInstall=!0',
     updater+'.autoUpdater.autoDownload=!1,'+updater+'.autoUpdater.autoInstallOnAppQuit=!1,'+updater+'.autoUpdater.autoRunAppAfterInstall=!0'),
    ('q9.checkForUpdates(e.forceInstall)',
     'this.client.assetServerModule.logger.info(`Server-requested launcher update blocked by Patchwork.`)')
]
if args.version=='3.8.2-ow':
    # The launcher already limits install-on-exit to macOS and its server push passes no argument.
    update_pairs = [
        ('async checkForUpdates(e=!1){!this.canCheckForUpdates()',
         'async checkForUpdates(e=!1){if(!e){this.logger.info(`Automatic launcher updates disabled by Patchwork.`);return}!this.canCheckForUpdates()')
    ]
update_ops=[]
for old,new in update_pairs:
    name='dist-electron/electron/main.js'
    assert entries[name].decode('utf-8').count(old)==1,old
    update_ops.append(dict(kind='asarTextReplace',file=asar_file,sha256=lunar.sha(asar_data),entry=name,entrySha256=lunar.sha(entries[name]),find=old,replacement=new,count=1))
for old,new in pairs:
    names=[name for name,data in entries.items() if data.decode('utf-8').count(old)==1]
    assert len(names)==1,(old,names)
    name=names[0]
    op=dict(kind='asarTextReplace',file=asar_file,sha256=lunar.sha(asar_data),entry=name,entrySha256=lunar.sha(entries[name]),find=old,replacement=new,count=1)
    (cosmetic_ops if old.startswith(('Jme=','SS=async')) else clean_ops).append(op)
if args.version=='3.8.2-ow':
    # One hash-only guard covers the patched game and bootstrap JARs; the verifier no longer inspects file names.
    name='dist-electron/electron/main.js'
    verify_prefix='if(r===n.hash)return{reason:wd.Matched};'
    assert entries[name].decode('utf-8').count(verify_prefix)==1
    verify_guard='if(r===`'+game_sha1+'`||r===`'+bootstrap_sha1+'`)return{reason:wd.Matched};'+verify_prefix
    clean_ops.append(dict(kind='asarTextReplace',file=asar_file,sha256=lunar.sha(asar_data),entry=name,entrySha256=lunar.sha(entries[name]),find=verify_prefix,replacement=verify_guard,count=1))
startup_spec=importlib.util.spec_from_file_location('startup',root/'patch_startup.py')
startup=importlib.util.module_from_spec(startup_spec); startup_spec.loader.exec_module(startup)
assert lunar.sha(genesis.read_bytes())==startup.GENESIS_SHA256
with zipfile.ZipFile(genesis) as z:
    old=z.read(startup.HTTP_ENTRY)
    new,edits=startup.patch_http(old,lunar.ClassFile)
startup_ops=[dict(kind='jarEntrySplice',file='.lunarclient/offline/multiver/genesis-0.1.0-SNAPSHOT-all.jar',sha256=startup.GENESIS_SHA256,entry=startup.HTTP_ENTRY,entrySha256=lunar.sha(old),resultSha256=lunar.sha(new),edits=edits)]
for helper_name in ('BootstrapDownloads.class','BootstrapDownloads$Origin.class'):
    bootstrap_helper=(root/'helper'/'local'/'lunar'/helper_name).read_bytes()
    startup_ops.append(dict(kind='jarEntryAdd',file='.lunarclient/offline/multiver/genesis-0.1.0-SNAPSHOT-all.jar',sha256=startup.GENESIS_SHA256,entry='local/lunar/'+helper_name,entrySha256=lunar.sha(bootstrap_helper),dataBase64=b64(bootstrap_helper)))
bootstrap_sha1=args.bootstrap_sha1
matched='WS' if args.version=='3.7.17-ow' else 'yS'
if args.version=='3.8.2-ow':
    verify_prefix=None
else:
    verify_prefix='if(t===e.expectedHash)return{reason:'+matched+'.Matched};'
    verify_guard='if((0,S.basename)(e.location)===`genesis-0.1.0-SNAPSHOT-all.jar`){if(e.expectedHash===`'+startup.GENESIS_SHA1+'`&&t===`'+bootstrap_sha1+'`)return{reason:'+matched+'.Matched};throw Error(`Bootstrap download patch: bootstrap file or version changed. Restore the patch before updating.`)}'+verify_prefix
    name='dist-electron/electron/main.js'
    assert entries[name].decode('utf-8').count(verify_prefix)==1
    startup_ops.append(dict(kind='asarTextReplace',file=asar_file,sha256=lunar.sha(asar_data),entry=name,entrySha256=lunar.sha(entries[name]),find=verify_prefix,replacement=verify_guard,count=1))
promotion_ops=[]
if args.version=='3.8.2-ow':
    ui_version='b7f7c0f5e778a58395ed2ba1c298b996b3e3b446'
    ui_dir='.lunarclient/ui/'+ui_version+'/static/'
    index_sha='14597a67015dafa82e6985681e651e00f39080dabde1d346dc279a16cec0de01'
    index_data=(args.original_dir/'index.js').read_bytes()
    assert lunar.sha(index_data)==index_sha
    promotion_pairs=[
      ('b9(q.home,y=>{a(y.buttons)})','b9(q.home,y=>{a(y.buttons.filter(w=>w.id!=="settings.labels.store"&&w.id!=="gui.components.discover"))})'),
      ('i.jsxs(i.Fragment,{children:[i.jsx(HE1,{coins:W,onMouseDown:()=>{q.playClickSound(),q.home.theme.openStoreCoins()}}),i.jsx(mN1,{}),i.jsx(pO1,','i.jsxs(i.Fragment,{children:[i.jsx(pO1,'),
      ('i.jsxs(i.Fragment,{children:[e&&i.jsx(ZN1,{reward:e,onSuccess:u=>{o(u)}}),a&&i.jsx(IN1,{progress:r}),d&&i.jsx(qN1,{}),i.jsx("div",{style:{zIndex:"-1",minWidth:0','i.jsxs(i.Fragment,{children:[i.jsx("div",{style:{zIndex:"-1",minWidth:0'),
      ('(e==null?void 0:e.includes("blog"))&&n.length>0&&!o&&i.jsx(EE1,{posts:n,duration:5})','null'),
      ('k.includes(V3.PROMOTION_TYPE_VIDEO)?i.jsx(ZW1,{uuid:o==null?void 0:o.uuid}):i.jsx(aN1,{showDiscordCta:v,uuid:o==null?void 0:o.uuid})','null'),
      ('(e==null?void 0:e.includes("radio"))&&!o&&i.jsx(fO1,{title:t.currentSong,subtitle:"Courtesy of Epidemic Sounds",','false&&i.jsx(fO1,{title:t.currentSong,subtitle:"Courtesy of Epidemic Sounds",'),
      ('(h==null?void 0:h.includes("wrapped"))&&i.jsx(jn,{title:d.year+" Wrapped",description:"View your year on Lunar Client!",','false&&i.jsx(jn,{title:d.year+" Wrapped",description:"View your year on Lunar Client!",'),
      ('showCountdown:M&&!!(a!=null&&a.includes("countdown")),','showCountdown:!1,'),
    ]
    text=index_data.decode('utf-8')
    for old,new in promotion_pairs:
        assert text.count(old)==1,old
        text=text.replace(old,new)
    promotion_ops=[dict(kind='textReplace',file=ui_dir+'index.js',sha256=index_sha,find=old,replacement=new,count=1) for old,new in promotion_pairs]
    promotion_ops.append(dict(kind='textReplace',file=ui_dir+'index5.js',sha256='f6d527ab5101cd9d74154fa2d28b6b156ee8d1599722811f1437feb41ad30d96',find='t.jsx(ri,{children:t.jsx(H,{icon:t.jsxs("svg",{',replacement='false&&t.jsx(ri,{children:t.jsx(H,{icon:t.jsxs("svg",{',count=1))
    promotion_ops.append(dict(kind='textReplace',file=ui_dir+'cosmetic-preview-escape-menu.js',sha256='2419fd1acd9a998f97e1b01bd159df0b78197470b0d7010edd96ce28cd5b5261',find='showBackToStore:!0,showInstantCheckout:s!==void 0,showPreviewCosmetics:l',replacement='showBackToStore:!1,showInstantCheckout:!1,showPreviewCosmetics:l',count=1))
else:
    promotions_spec=importlib.util.spec_from_file_location('promotions',root/'patch_promotions.py')
    promotions=importlib.util.module_from_spec(promotions_spec); promotions_spec.loader.exec_module(promotions)
    ui_data=(args.original_dir/'index.js').read_bytes()
    promotions.patch_ui(ui_data)
    promotion_ops=[dict(kind='textReplace',file=promotions.UI_FILE,sha256=promotions.UI_SHA256,find=old,replacement=new,count=1) for old,new in promotions.REPLACEMENTS]
versions={'clean-launcher':'0.1.2','local-cosmetics':'0.1.2','disable-auto-updates':'0.1.0','bootstrap-download-fallback':'0.1.1','clean-game-promotions':'0.1.0'}
if args.version=='3.8.2-ow':
    versions={'clean-launcher':'0.1.5','local-cosmetics':'0.1.4','disable-auto-updates':'0.1.1','bootstrap-download-fallback':'0.1.3','clean-game-promotions':'0.1.2'}
app_version={'3.7.17-ow':'3.7.17-ow / multiver 29a43e6','3.7.24-ow':'3.7.24-ow / multiver 29a43e6','3.8.2-ow':'3.8.2-ow / game v2.23.26-2649'}[args.version]
pack_version='0.2.2' if args.version=='3.8.2-ow' else '0.1.6'
if args.version=='3.8.2-ow':
    clean_description=('Selling-only: hides the launcher video promotion and ad slots, the premium banner, promotional inbox notifications, the Styngr price link and external/promotion home feed entries. Navigation, server list, news, carousel, announcements and the normal Home layout stay stock. Disables one Electron integrity fuse; this invalidates the executable signature and removes embedded ASAR validation. Tested on copies only; launchpad and Mission Control coverage remains unverified.')
else:
    clean_description=('Experimental: hides shared launcher/status-window ads, news, featured servers, carousel, marketing links, radio upsells and promotional inbox rows. Centers the Home launch card and Friends panel in a bounded two-column layout. Clears layout alerts including service announcements. Disables one Electron integrity fuse; this invalidates the executable signature and removes embedded ASAR validation. Both packs tested on copies; launchpad and Mission Control checked live on 3.7.24-ow. Full UI coverage remains unverified.')
updates_description=('Stops automatic launcher update checks at startup, on timers and after channel changes. Blocks server-requested launcher updates, including force-install requests'
    + ('; installation on app exit is already disabled outside macOS.' if args.version=='3.8.2-ow' else ', and disables installation on app exit.')
    + ' Manual Check for updates remains available; restore patches before updating Lunar. Requires Remove ads and promotions for its launcher archive compatibility change. Game/runtime downloads during Minecraft launch are separate and remain unchanged.')
pack=dict(schemaVersion=1,id='lunar-local-'+args.version.replace('.','-'),appId='lunar-client',appName='Lunar Client',appVersion=app_version,packVersion=pack_version,minimumPatcherVersion='0.9.2',versionFile=asar_file,versionSha256=lunar.sha(asar_data),author='MrCool-888',source='https://github.com/MrCool-888/patchwork-patches',patches=[
    dict(id='clean-launcher',name='Remove ads and promotions',category='Launcher',version=versions['clean-launcher'],status='ready',description=clean_description,operations=clean_ops),
    dict(id='local-cosmetics',name='Local cosmetics',category='Game',version=versions['local-cosmetics'],status='ready',dependencies=['clean-launcher'],description='Experimental: local outfit/badge mutations, inspected outgoing cosmetic push suppressed, and built-in cloth cloak physics available through Locker. Select Local Outfit, Equip a cloak, and enable Cloth Cloak beneath the character preview. Cloth settings save locally; Render Cloth Cloaks must be enabled in Lunar cosmetic settings. Requires account/default outfit/catalog assets. Unequip online cosmetics BEFORE applying; saved online outfits can remain visible to others. Login/assets use the network; emotes/sprays are outside scope and favorites are not persisted. Restore before game updates. Multiplayer privacy remains unverified.',operations=cosmetic_ops),
    dict(id='disable-auto-updates',name='Disable automatic updates',category='Launcher',version=versions['disable-auto-updates'],status='ready',dependencies=['clean-launcher'],description=updates_description,operations=update_ops),
    dict(id='bootstrap-download-fallback',name='Faster bootstrap download fallback',category='Game',version=versions['bootstrap-download-fallback'],status='ready',dependencies=['clean-launcher'],description='Optional: limits connection establishment to 15 seconds and tries each existing Maven repository once. After a repository connection times out, skips that origin for subsequent Maven artifacts in the same JVM, avoiding repeated 15-second waits on cold-cache launches such as 26.3. A fresh launch retries all origins. Keeps the 180-second request deadline, reachable repository order, cached archive checks and download validation. Single-URL retry behavior remains unchanged. Supports only the exact tested Genesis fingerprint. Restore before updating Lunar. Cannot recover a dependency unavailable from every remaining repository.',operations=startup_ops),
    dict(id='clean-game-promotions',name='Remove in-game promotions',category='Game',version=versions['clean-game-promotions'],status='ready',description=('Experimental: hides main-menu Store/Discover buttons, news carousel, coin purchase control, Medal quests/rewards, promotional video and Discord reward cards, countdown, Wrapped card and partner radio widget. Removes the Locker shop/Purchase Lunar+ link and preview checkout/back-to-store controls. Keeps Singleplayer, Multiplayer, Locker/local outfits, theme selector, ordinary alerts and preview exit controls. Requires the exact inspected extracted UI bundle '+(ui_version[:7] if args.version=='3.8.2-ow' else 'b6d39b2')+'; changing UI builds or re-extracting the cache can remove the cleanup. No launcher/game/bootstrap verification bypass is added. Automated checks passed; live game testing is requested from the user.'),operations=promotion_ops)
])
args.output_dir.mkdir(parents=True,exist_ok=True)
out=args.output_dir/('LunarClient-'+args.version+'.patchwork.json'); out.write_text(json.dumps(pack,indent=2)+'\n',encoding='utf-8',newline='\n')
print(json.dumps({'file':str(out),'size':out.stat().st_size,'gameEntryEditCounts':[len(x.get('edits',[])) for x in jar_ops],'launcherEdits':len(clean_ops)-1,'gameSHA1':game_sha1}))
