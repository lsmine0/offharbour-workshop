# Python 2.7. Victory-only native water trail routing; no new surface or particles.
import math
import sys
import weakref
import traceback
import Math
import BigWorld
from gui.mods.offhangar2 import drive, battle
TARGETS = {'HP_Track_LFront':('HP_Victory_Water_BowL',-4.8,29.5,2.2),
 'HP_Track_RFront':('HP_Victory_Water_BowR',4.8,29.5,2.2),
 'HP_Track_LRear':('HP_Victory_Water_SternL',-5.8,-28.,2.8),
 'HP_Track_RRear':('HP_Victory_Water_SternR',5.8,-28.,2.8)}
CONTACT_ABOVE = .20
MAX_SUBMERGENCE = 2.5
_hooks=[]
_managers=[]
_enabled=False
_water=None
_installed=False
_wait_said=False

def _is_water_trail(name):
    value=name.replace('\\','/').lower()
    return (value.startswith(('particles/tank/movement/water/trail_medium_',
                              'particles/tank/movement/water/trail_large_'))
            and '_underwater_' not in value)

def _trail(effect):
    # Actual PixieNode.pyc uses this exact private field; see ABI evidence.
    return _is_water_trail(getattr(effect,'_PixieEffect__effectName',''))

def _nodes(manager):
    for selector in manager._CustomEffectManager__selectors or ():
        for node in selector.effectNodes or ():
            if node is not None:
                yield selector,node

def _current(manager):
    try:
        vehicle=manager._CustomEffectManager__vehicle
        state=getattr(drive,'_states',{}).get(vehicle.id) if vehicle is not None else None
        if (state is None or not _water._mine(state) or not battle.arenaLive()
                or not drive._isAlive(vehicle) or getattr(vehicle,'spaceID',state.spaceID)!=state.spaceID):
            return None
        model=manager._CustomEffectManager__appearance.compoundModel
        world=Math.Matrix(model.matrix)
        samples={}
        for track,(name,x,z,scale) in TARGETS.items():
            point=world.applyPoint(Math.Vector3(x,0.,z))
            surface=_water._waterY(point.x,point.z)
            # Design-waterline HP must actually intersect real water. No bed
            # depth / float slot / tank WaterSensor is an FX prerequisite.
            wet=(surface is not None and -CONTACT_ABOVE <= surface-point.y <= MAX_SUBMERGENCE)
            samples[track]=(surface,point,wet)
        return {'state':state,'model':model,'world':world,'samples':samples,
                'wet':any(s[2] for s in samples.values()),'speed':abs(float(state.speed)),
                'sideL':any(s[2] for n,s in samples.items() if n.startswith('HP_Track_L')),
                'sideR':any(s[2] for n,s in samples.items() if n.startswith('HP_Track_R'))}
    except (AttributeError,ReferenceError,TypeError,ValueError):
        return None

class _SurfaceSensor(object):
    __slots__=('_source',)
    def __init__(self,source):self._source=source
    @property
    def isUnderWater(self):return False
    def __getattr__(self,name):return getattr(self._source,name)

def _safe_remap(node, to_name, model):
    # Actual EffectNode.remapNode swaps __remappedNode BEFORE detach().
    # Detach while the old node is still authoritative, otherwise an active
    # cached Pixie can remain attached to the donor track (test actual pyc).
    effects=(getattr(node,'_EffectNode__effects',{}) or {}).values()
    active=[effect for effect in effects if effect.enabled]
    for effect in active:effect.deactivate()
    node.remapNode(node.nodeName,to_name,model)
    for effect in active:effect.attach()

def _restore_one(record):
    node,model,target,original,particles,provider=record
    for pixie,scale in particles.values():
        try:pixie.scale=scale
        except (AttributeError,ReferenceError):pass
    try:
        provider.translation=original
        _safe_remap(node,'',model)
    except (AttributeError,ReferenceError):pass

def _restore(manager):
    for record in getattr(manager,'_victoryWakeNodes',{}).values():
        _restore_one(record)
    manager._victoryWakeNodes={}
    manager._victoryWakeGain=0.
    manager._victoryWakeTime=BigWorld.time()

def _diagnose(manager,current):
    now=BigWorld.time()
    if getattr(manager,'_victoryWakeDumps',0)>=3 or now-getattr(manager,'_victoryWakeDumpAt',-20.)<10.:
        return
    manager._victoryWakeDumps=getattr(manager,'_victoryWakeDumps',0)+1
    manager._victoryWakeDumpAt=now
    names=[]
    for selector,node in _nodes(manager):
        if len(names)>=16:break
        effects=getattr(node,'_EffectNode__effects',None)
        values=list(effects.values()) if hasattr(effects,'values') else []
        names.append((type(selector).__name__,type(node).__name__,getattr(node,'nodeName',None),
                      getattr(node,'_name',None),type(effects).__name__,len(values),
                      [getattr(e,'_PixieEffect__effectName',getattr(e,'_name','?')) for e in values if _trail(e)][:4]))
    print('[VICTORY-WAKE] ABI id=%s nodes=%r' %(current['state'].vehicleID,names))

def _peek(obj,name,default=None):
    try:return getattr(obj,name,default)
    except Exception as error:return '<%s>'%type(error).__name__

def _hp_abi(manager,name,node,phase,provider=None):
    seen=getattr(manager,'_victoryWakeHPSeen',set())
    key=(phase,name)
    if key in seen or len(seen)>=8:return
    seen.add(key);manager._victoryWakeHPSeen=seen
    local=_peek(node,'local');matrix=_peek(node,'localMatrix')
    def xyz(value):
        if value is None:return None
        try:return tuple(round(float(getattr(value,axis)),4) for axis in ('x','y','z'))
        except (AttributeError,TypeError,ValueError):return None
    print('[VICTORY-WAKE] HP phase=%s name=%s node=%s local=%s localMatrix=%s localHasTranslation=%s matrixHasTranslation=%s localXYZ=%r matrixXYZ=%r boundProvider=%s providerXYZ=%r' %
          (phase,name,type(node).__name__,type(local).__name__,type(matrix).__name__,
           _peek(local,'translation') is not None,_peek(matrix,'translation') is not None,
           xyz(_peek(local,'translation')),xyz(_peek(matrix,'translation')),
           type(provider).__name__,xyz(_peek(provider,'translation'))))

def _status(manager,current,sensor,stage):
    # Runs outside _update: dry gates and prepare/attach failures retain their
    # water/pointY and selector evidence. At most 32 snapshots per manager.
    try:
        now=BigWorld.time();wet=tuple(s[2] for n,s in sorted(current['samples'].items()))
        events=getattr(manager,'_victoryWakeStatusEvents',set())
        event=stage if stage.endswith('error') else ('first-wet' if any(wet) else None)
        urgent=event is not None and event not in events
        if getattr(manager,'_victoryWakeStatusCount',0)>=32:return
        if not urgent and now-getattr(manager,'_victoryWakeStatusAt',-10.)<5.:return
        if urgent:events.add(event);manager._victoryWakeStatusEvents=events
        manager._victoryWakeStatusAt=now
        manager._victoryWakeStatusCount=getattr(manager,'_victoryWakeStatusCount',0)+1
        matched=enabled=loaded=0;active=[]
        for selector,node in _nodes(manager):
            effects=(getattr(node,'_EffectNode__effects',{}) or {}).values()
            trails=[effect for effect in effects if _trail(effect)]
            if getattr(node,'nodeName','') in TARGETS and trails:matched+=1
            for effect in effects:
                path=getattr(effect,'_PixieEffect__effectName','')
                if '/water/' not in path.replace('\\','/').lower():continue
                pixie=getattr(effect,'_PixieEffect__pixieRef',None)
                on=bool(getattr(effect,'enabled',False))
                if _trail(effect):
                    enabled+=int(on);loaded+=int(pixie is not None)
                if (on or pixie is not None) and len(active)<8:
                    active.append((node.nodeName,path,on,type(pixie).__name__,_peek(pixie,'scale')))
        state=current['state'];f=getattr(state,_water.SLOT,None)
        samples=[(n,s[0],round(s[1].y,3),round(s[0]-s[1].y,3) if s[0] is not None else None,s[2])
                 for n,s in sorted(current['samples'].items())]
        variables=getattr(manager,'_CustomEffectManager__variableArgs',{}) or {}
        values=dict((name,variables.get(name)) for name in
                    ('speed','direction','deltaR','deltaL','directionR','directionL','matkindR','matkindL','isUnderWater','commonSlip'))
        water_sensor=dict((name,_peek(sensor,name)) for name in ('isInWater','isUnderWater','waterHeight'))
        print('[VICTORY-WAKE] status stage=%s id=%s space=%s speed=%.3f gain=%.3f matched=%s hp=%s trails=%s enabled=%s fxwet=%s floatwet=%s samples=(HP,water,pointY,water-pointY,wet)%r vars=%r sensor=%r active=(HP,path,enabled,pixieType,scale)%r' %
              (stage,state.vehicleID,state.spaceID,current['speed'],getattr(manager,'_victoryWakeGain',0.),
               matched,len(getattr(manager,'_victoryWakeNodes',{})),loaded,enabled,sum(wet),
               f.get('wet',0.) if f is not None else None,samples,values,water_sensor,active))
    except Exception as error:
        if not getattr(manager,'_victoryWakeStatusError',False):
            manager._victoryWakeStatusError=True
            print('[VICTORY-WAKE] status error: %s: %s'%(type(error).__name__,error))

def _error(manager,phase,error):
    key='_victoryWakeError_'+phase
    if not getattr(manager,key,False):
        setattr(manager,key,True)
        print('[VICTORY-WAKE] %s error: %s: %s\n%s' %
              (phase,type(error).__name__,error,traceback.format_exc(limit=4)))

def _update(manager,current,advance=True):
    records=getattr(manager,'_victoryWakeNodes',{})
    _managers[:]=[ref for ref in _managers if ref() is not None]
    if not any(ref() is manager for ref in _managers):_managers.append(weakref.ref(manager))
    model=current['model'];world=current['world']
    inverse=Math.Matrix(world);inverse.invert()
    now=BigWorld.time();gain=getattr(manager,'_victoryWakeGain',0.)
    if advance:
        wanted=max(0.,min(1.,(current['speed']-.35)/1.7))
        last=getattr(manager,'_victoryWakeTime',now)
        dt=max(0.,min(.25,now-last));manager._victoryWakeTime=now
        gain+=(wanted-gain)*(1.-math.exp(-dt/(.65 if wanted>gain else 1.1)))
        manager._victoryWakeGain=gain
    live=set(id(getattr(e,'_PixieEffect__pixieRef',None))
             for selector,node in _nodes(manager)
             for e in (getattr(node,'_EffectNode__effects',{}) or {}).values())
    for record in records.values():
        for key,(pixie,original_scale) in list(record[4].items()):
            if key not in live:
                try:pixie.scale=original_scale
                except (AttributeError,ReferenceError):pass
                del record[4][key]
    count=0;matched=0
    for selector,node in _nodes(manager):
        track=getattr(node,'nodeName','')
        if track not in TARGETS:continue
        trails=[e for e in (getattr(node,'_EffectNode__effects',{}) or {}).values() if _trail(e)]
        if not trails:continue
        matched+=1
        sidewet=current['sideL'] if track.startswith('HP_Track_L') else current['sideR']
        if not sidewet:
            record=records.pop(id(node),None)
            if record is not None:_restore_one(record)
            continue
        name,x,z,scale=TARGETS[track]
        if id(node) not in records:
            target=model.node(name)
            if target is None:raise ValueError('missing dedicated ship HP '+name)
            # A native PyModelNode has local=None until model.node(name,
            # Matrix) binds a provider. Read the original transform from
            # localMatrix, as actual PixieNode.EffectNode does, BEFORE remap.
            _hp_abi(manager,name,target,'before')
            original_matrix=Math.Matrix(target.localMatrix)
            original=Math.Vector3(original_matrix.translation)
            _safe_remap(node,name,model)
            # Keep the exact writable Matrix we bind. CompoundModel wrappers
            # may keep .local opaque even though the provider is installed.
            provider=Math.Matrix(original_matrix)
            model.node(name,provider)
            target=node.node
            _hp_abi(manager,name,target,'after',provider)
            records[id(node)]=(node,model,target,original,{},provider)
            manager._victoryWakeNodes=records
        unused,unused2,target,original,particles,provider=records[id(node)]
        surface,point,wet=current['samples'][track]
        if wet:
            point=Math.Vector3(point);point.y=surface+.025
            provider.translation=inverse.applyPoint(point)
        local_gain=gain if wet else 0.
        for effect in trails:
            pixie=getattr(effect,'_PixieEffect__pixieRef',None)
            if pixie is not None:
                # Native cached attachments may be reused or cloned from an
                # already scaled pixie. Unit is invariant; never read a moving
                # scale back as a new baseline or compound scale/gain again.
                if id(pixie) not in particles:particles[id(pixie)]=(pixie,1.)
                pixie.scale=scale*local_gain
                if wet:count+=1
    manager._victoryWakeNodes=records
    if advance:_diagnose(manager,current)

def _install():
    global _installed
    if _installed:return
    from CustomEffectManager import CustomEffectManager as cls
    import material_kinds
    original=vars(cls)['update']
    static=vars(cls)['_CustomEffectManager__getScrollParams']
    scroll=getattr(cls,'_CustomEffectManager__getScrollParams')
    water_kind=material_kinds.getWaterMatKind()
    context=[None]
    def update(manager,wheels,engine,sensor):
        current=_current(manager) if _enabled else None
        stage='dry'
        # Bounded ABI dump also covers strict Victory with no eligible HPs.
        if current is not None:
            try:
                _diagnose(manager,current)
                if current['wet']:_update(manager,current,False)
                else:_restore(manager)
            except Exception as error:
                _error(manager,'prepare',error)
                _restore(manager)
        elif getattr(manager,'_victoryWakeNodes',None):_restore(manager)
        previous=context[0];context[0]=[current,0] if current is not None else None
        selector_sensor=_SurfaceSensor(sensor) if current is not None and current['wet'] else sensor
        try:result=original(manager,wheels,engine,selector_sensor)
        finally:context[0]=previous
        if current is not None and current['wet']:
            try:
                _update(manager,current);stage='updated'
            except Exception as error:
                _error(manager,'attach',error);stage='attach-error'
                _restore(manager)
        if current is not None:_status(manager,current,sensor,stage)
        return result
    def contact(delta,hit,material,direction):
        ctx=context[0]
        if _enabled and ctx is not None:
            current,index=ctx;ctx[1]+=1
            # Actual CEM bytecode calls right, then left. Native slip/direction
            # and the complete OH2 wrapper chain remain authoritative.
            wet=current['sideR'] if index==0 else current['sideL']
            if wet:return scroll(delta,True,water_kind,direction)
            if material==water_kind:return scroll(delta,False,-1,direction)
        return scroll(delta,hit,material,direction)
    replacement=staticmethod(contact)
    setattr(cls,'update',update);setattr(cls,'_CustomEffectManager__getScrollParams',replacement)
    _hooks.extend([(cls,'update',original,update),(cls,'_CustomEffectManager__getScrollParams',static,replacement)])
    _installed=True
    module=sys.modules.get('gui.mods.mod_oh2_track_fx')
    print('[VICTORY-WAKE] installed after live Victory animate; OH2 trackfx wrappers=%s; large+medium; independent real HP water contact' %len(getattr(module,'_patched',())))

def on_step(state):
    global _wait_said
    if not _enabled or not _water._mine(state) or not battle.arenaLive():return
    vehicle=BigWorld.entity(state.vehicleID)
    if vehicle is None or not drive._isAlive(vehicle):return
    # OH2's init schedules an ABI-hash audit. Wait for that actual pending
    # callback to finish; no guessed fixed delay and no restoration of old hooks.
    module=sys.modules.get('gui.mods.mod_oh2_track_fx')
    if module is not None and getattr(module,'_state',{}).get('pending') is not None:
        if not _wait_said:
            print('[VICTORY-WAKE] waiting for OH2 trackfx pending init');_wait_said=True
        return
    _install()

def init(water):
    global _enabled,_water
    if _enabled:return
    _water=water;_enabled=True
    print('[VICTORY-WAKE] armed SURFACE_ABSOLUTE_20261204_002; CEM unchanged until live Victory animate after OH2 pending init')

def fini():
    global _enabled,_installed
    _enabled=False
    for ref in _managers:
        manager=ref()
        if manager is not None:_restore(manager)
    _managers[:]=[]
    while _hooks:
        holder,key,previous,installed=_hooks.pop()
        if vars(holder).get(key) is installed:setattr(holder,key,previous)
    _installed=False
