"""Bounded two-way solid checks for explicit prepared convex inputs.

This checks closed oriented source shells and deterministic surface/interior
samples in both directions. It detects stale/shifted/enlarged host compounds,
but it is intentionally not an exact Boolean-union equivalence certificate.
"""
from __future__ import annotations
import collections
import numpy as np
from .tagfile import fail


def _shells(positions,indices,weld_tolerance):
    # Weld only for topology; all geometry tests use unmodified source points.
    keys=np.rint(positions/weld_tolerance).astype(np.int64)
    lookup={};remap=[]
    for key in keys:
        value=tuple(map(int,key))
        if value not in lookup:
            lookup[value]=len(lookup)
        remap.append(lookup[value])
    faces=np.asarray(remap,dtype=np.int64)[indices]
    edges=collections.defaultdict(list)
    neighbors=[set() for _ in faces]
    for fi,tri in enumerate(faces):
        if len(set(map(int,tri)))!=3:
            fail('SOURCE_SOLID_TOPOLOGY','Welding collapses a source triangle')
        for k in range(3):
            a,b=int(tri[k]),int(tri[(k+1)%3])
            edges[tuple(sorted((a,b)))].append((fi,a,b))
    for edge,rows in edges.items():
        if len(rows)!=2 or rows[0][1:]!=rows[1][1:][::-1]:
            fail('SOURCE_SOLID_TOPOLOGY','Prepared solids need closed consistently oriented source shells',edge=edge)
        a,b=rows[0][0],rows[1][0]
        neighbors[a].add(b);neighbors[b].add(a)
    visited=set();shells=[]
    source=positions[indices]
    for seed in range(len(faces)):
        if seed in visited:
            continue
        todo=[seed];component=[]
        while todo:
            fi=todo.pop()
            if fi in visited:
                continue
            visited.add(fi);component.append(fi);todo.extend(neighbors[fi]-visited)
        triangles=source[component]
        volume=float(np.sum(np.einsum('ij,ij->i',triangles[:,0],np.cross(triangles[:,1],triangles[:,2])))/6.)
        if not np.isfinite(volume) or volume<=1e-12:
            fail('SOURCE_SOLID_ORIENTATION','Source solid shells must have positive signed volume')
        shells.append(triangles)
    return shells


def _surface_samples(triangles):
    a,b,c=triangles[:,0],triangles[:,1],triangles[:,2]
    return np.concatenate((a,b,c,(a+b)/2,(a+c)/2,(b+c)/2,(a+b+c)/3))


def _near_surface(points,triangles,tolerance):
    """Euclidean point-to-triangle tolerance, independently of winding sign."""
    a,b,c=triangles[:,0],triangles[:,1],triangles[:,2]
    ab,ac=b-a,c-a
    normals=np.cross(ab,ac)
    norm=np.linalg.norm(normals,axis=1)
    normals=normals/norm[:,None]
    d00=np.sum(ab*ab,axis=1);d01=np.sum(ab*ac,axis=1);d11=np.sum(ac*ac,axis=1)
    denominator=d00*d11-d01*d01
    result=[]
    for start in range(0,len(points),128):
        p=points[start:start+128]
        ap=p[:,None,:]-a
        distance=np.sum(ap*normals,axis=2)
        projection=ap-distance[:,:,None]*normals
        d20=np.sum(projection*ab,axis=2);d21=np.sum(projection*ac,axis=2)
        v=(d11*d20-d01*d21)/denominator
        w=(d00*d21-d01*d20)/denominator
        # Small barycentric roundoff allowance does not replace distance bound.
        within=(v>=-1e-8)&(w>=-1e-8)&(v+w<=1+1e-8)
        nearest=np.where(within,distance*distance,np.inf)
        for x,y in ((a,b),(b,c),(c,a)):
            edge=y-x;edge2=np.sum(edge*edge,axis=1)
            alpha=np.clip(np.sum((p[:,None,:]-x)*edge,axis=2)/edge2,0.,1.)
            delta=p[:,None,:]-(x+alpha[:,:,None]*edge)
            nearest=np.minimum(nearest,np.sum(delta*delta,axis=2))
        result.extend(np.min(nearest,axis=1)<=tolerance*tolerance)
    return np.asarray(result,dtype=bool)


def _inside_source(points,shells,tolerance):
    inside=np.zeros(len(points),dtype=bool)
    for triangles in shells:
        for start in range(0,len(points),128):
            p=points[start:start+128]
            v=triangles[None,:,:,:]-p[:,None,None,:]
            lengths=np.linalg.norm(v,axis=3)
            a,b,c=v[:,:,0],v[:,:,1],v[:,:,2]
            determinant=np.einsum('ijk,ijk->ij',a,np.cross(b,c))
            denominator=(lengths[:,:,0]*lengths[:,:,1]*lengths[:,:,2]+
                         np.sum(a*b,axis=2)*lengths[:,:,2]+
                         np.sum(b*c,axis=2)*lengths[:,:,0]+
                         np.sum(c*a,axis=2)*lengths[:,:,1])
            winding=np.sum(2*np.arctan2(determinant,denominator),axis=1)/(4*np.pi)
            inside[start:start+len(p)]|=np.abs(winding)>.5
    missing=np.flatnonzero(~inside)
    if len(missing):
        surface=np.concatenate(shells)
        inside[missing]=_near_surface(points[missing],surface,tolerance)
    return inside


def validate_solid_samples(positions,indices,compound,tag,*,tolerance_m=5e-6,weld_tolerance_m=1e-6):
    shells=_shells(positions,indices,weld_tolerance_m)
    source_triangles=positions[indices]
    source_samples=_surface_samples(source_triangles)
    covered=np.zeros(len(source_samples),dtype=bool)
    physical_samples=[]
    for child in compound['children']:
        points=child['points']
        planes=np.frombuffer(tag.item(child['array_items']['planes']),dtype='<f4').reshape(-1,4).astype(float)
        for start in range(0,len(source_samples),256):
            values=source_samples[start:start+256]@planes[:,:3].T+planes[:,3]
            covered[start:start+len(values)]|=np.all(values<=tolerance_m,axis=1)
        samples=[points,points.mean(0)[None,:]]
        for poly in child['polygons']:
            q=points[poly]
            samples.append((q+np.roll(q,-1,axis=0))/2)
            samples.append(q.mean(0)[None,:])
        physical_samples.extend(samples)
    if not covered.all():
        fail('SOLID_SOURCE_COVERAGE','Prepared convex union omits source vertices/edge midpoints/face centers',
             uncovered_samples=int(np.sum(~covered)))
    points=np.concatenate(physical_samples)
    # Deduplicate geometric probes, retaining original coordinate values.
    _,unique=np.unique(np.round(points/1e-8).astype(np.int64),axis=0,return_index=True)
    points=points[np.sort(unique)]
    contained=_inside_source(points,shells,tolerance_m)
    if not contained.all():
        fail('SOLID_HOST_GEOMETRY','Prepared convex child samples lie outside the source solid union',
             outside_samples=int(np.sum(~contained)),example_m=points[np.flatnonzero(~contained)[0]].tolist())
    actual=compound['points']
    source_min,source_max=source_triangles.reshape(-1,3).min(0),source_triangles.reshape(-1,3).max(0)
    if np.max(np.abs(actual.min(0)-source_min))>tolerance_m or np.max(np.abs(actual.max(0)-source_max))>tolerance_m:
        fail('SOLID_BOUNDS','Prepared solid extents differ from component-local source extents')
    return {'source_closed_oriented_shells':len(shells),'source_boundary_samples':len(source_samples),
            'convex_surface_and_interior_samples':len(points),'sampled_source_boundary_covered':True,
            'sampled_compound_contained_in_source_union':True,'sampled_coverage':True,
            'source_solid_equivalence_exact':False,'tolerance_m':tolerance_m,
            'weld_tolerance_m':weld_tolerance_m,'method':'closed shell topology + source-to-convex halfspaces + convex-to-source solid angle winding/surface distance'}
