# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Restricted parser for OrcaSlicer 2.5.4's little-endian 64-bit per-vendor OPC v2.
Originally verified on Windows fixtures; native POSIX acceptance is experimental.
Retains every original model/preset's serialized bytes while appending entries.
Wire layout based on OrcaSlicer v2.5.4 PresetCacheFormat.cpp, Config.hpp,
Preset.hpp, and Semver.hpp. No dependencies beyond Python.
"""
from __future__ import annotations
import dataclasses as dc
import struct, zlib, math
from pathlib import Path

MAGIC=0x4f52435a
VERSION=2
V=0x4000
TYPES={"coFloat":1,"coInt":2,"coString":3,"coPercent":4,"coFloatOrPercent":5,"coPoint":6,"coPoint3":7,"coBool":8,"coEnum":9,
       "coFloats":V+1,"coInts":V+2,"coStrings":V+3,"coPercents":V+4,"coFloatsOrPercents":V+5,"coPoints":V+6,"coBools":V+8,"coEnums":V+9,"coPointsGroups":V+10,"coIntsGroups":V+11}

# ============================================================
# BINARY ENCODING AND BOUNDED READING
# ============================================================

# Encode values in the OPC cache's little-endian format.
def pack(fmt,*a):return struct.pack("<"+fmt,*a)

# Encode a UTF-8 string with its length prefix.
def st(s):
    b=s.encode("utf-8");return pack("Q",len(b))+b

# Encode a sequence with its item count.
def seq(vals,encode=st):return pack("Q",len(vals))+b"".join(encode(x) for x in vals)
class Read:

    # Initialize the binary reader and current position.
    def __init__(self,b):self.b=b;self.i=0

    # Read the requested bytes and reject truncated data.
    def take(self,n):
        if n<0 or self.i+n>len(self.b):raise ValueError(f"Truncated at {self.i}, requested {n}")
        b=self.b[self.i:self.i+n];self.i+=n;return b

    # Decode a numeric value at the current position.
    def num(self,fmt):return struct.unpack("<"+fmt,self.take(struct.calcsize("<"+fmt)))[0]

    # Decode a bounded item count.
    def cnt(self,fmt="Q",maximum=100000):
        n=self.num(fmt)
        if n>maximum:raise ValueError(f"Bad count {n} at {self.i}")
        return n

    # Decode a length-prefixed UTF-8 string.
    def st(self):return self.take(self.cnt(maximum=16*1024*1024)).decode()

    # Decode a counted sequence using the requested reader.
    def seq(self,fn=None):
        fn=fn or self.st
        return [fn() for _ in range(self.cnt())]

    # Return a decoded value together with its original serialized bytes.
    def raw(self,fn):
        begin=self.i;result=fn();return result,self.b[begin:self.i]

# ============================================================
# VENDOR AND PRESET RECORDS
# ============================================================

@dc.dataclass
class Model:
    id:str;name:str;model_id:str;technology:int;family:str;variants:list;materials:list;bed_excluded:list;assets:list

    # Serialize a printer model record with its asset references.
    def encode(self):
        assert len(self.assets)==9
        return b"".join(map(st,(self.id,self.name,self.model_id)))+pack("B",self.technology)+st(self.family)+seq(self.variants)+seq(self.materials)+seq(self.bed_excluded)+b"".join(map(st,self.assets))

# Decode one printer model record from the cache.
def read_model(r):
    return Model(r.st(),r.st(),r.st(),r.num("B"),r.st(),r.seq(),r.seq(),r.seq(),[r.st() for _ in range(9)])

@dc.dataclass
class Vendor:
    key:str;name:str;id:str;version:str;url:str;changelog:str;models:list;default_filaments:list;default_sla:list

    # Serialize a vendor record and its associated models.
    def encode(self):
        return b"".join(map(st,(self.key,self.name,self.id,self.version,self.url,self.changelog)))+seq(self.models,lambda m:m.encode())+seq(self.default_filaments)+seq(self.default_sla)

@dc.dataclass
class Entry:
    name:str;subpath:str;values:dict;inherits:str;includes:list;description:str;instantiation:str;setting_id:str;filament_id:str;renamed_from:list;raw:bytes=b""

    # Serialize a preset entry and its typed setting values.
    def encode(self,cache):
        return st(self.name)+st(self.subpath)+pack("I",len(self.values))+b"".join(pack("H",cache.keys.index(k))+encode_val(cache,cache.types[cache.keys.index(k)],val) for k,val in sorted(self.values.items()))+st(self.inherits)+seq(self.includes)+st(self.description)+st(self.instantiation)+st(self.setting_id)+st(self.filament_id)+seq(self.renamed_from)

# ============================================================
# TYPED SETTING DECODING AND ENCODING
# ============================================================

# Decode a setting using the OPC type identifier.
def decode_val(r,cache,t):
    base=t&~V
    if base==9:

        # Convert a single enumeration value using the cache dictionary.
        def one():
            i=r.num("H")
            return cache.enums[i] if i else r.num("i")
        n=r.cnt("I")
        vals=[one() for _ in range(n)]
        if t==9:
            if len(vals)!=1:raise ValueError("bad scalar enum")
            return vals[0]
        return vals

    # Convert a single value using the selected OPC type.
    def scalar():
        if base in (1,4):return r.num("d")
        if base==2:return r.num("i")
        if base==3:return r.st()
        if base==5:return (r.num("d"),r.num("B"))
        if base==6:return (r.num("d"),r.num("d"))
        if base==7:return (r.num("d"),r.num("d"),r.num("d"))
        if base==8:return r.num("B")
        if base==10:return r.seq(lambda:(r.num("d"),r.num("d")))
        if base==11:return r.seq(lambda:r.num("i"))
        raise ValueError(f"unsupported option type {t}")
    return r.seq(scalar) if t&V else scalar()

# Encode a setting using the OPC type identifier.
def encode_val(cache,t,val):
    base=t&~V
    if base==9:
        vals=val if t&V else [val]

        # Convert a single enumeration value using the cache dictionary.
        def one(v):
            if isinstance(v,int):return pack("Hi",0,v)
            if v not in cache.enums:raise ValueError(f"enum {v} absent")
            return pack("H",cache.enums.index(v))
        return pack("I",len(vals))+b"".join(one(v) for v in vals)

    # Convert a single value using the selected OPC type.
    def scalar(v):
        if base in (1,4):return pack("d",v)
        if base==2:return pack("i",v)
        if base==3:return st(v)
        if base==5:return pack("dB",*v)
        if base==6:return pack("dd",*v)
        if base==7:return pack("ddd",*v)
        if base==8:return pack("B",v)
        if base==10:return seq(v,lambda x:pack("dd",*x))
        if base==11:return seq(v,lambda x:pack("i",x))
        raise ValueError(t)
    return seq(val,scalar) if t&V else scalar(val)

# ============================================================
# OPC CACHE PARSING AND SERIALIZATION
# ============================================================

class Cache:

    # Parse and validate the cache header, tables, and records.
    def __init__(self,b):
        magic,ver,n,crc=struct.unpack("<IIQI",b[:20])
        body=b[20:]
        if (magic,ver,n,crc)!=(MAGIC,VERSION,len(body),zlib.crc32(body)):
            raise ValueError("Unsupported or corrupt OPC")
        r=Read(body)
        assert r.num("I")==VERSION
        self.name=r.st();self.version=r.st()
        self.keys=r.seq();self.types=r.seq(lambda:r.num("H"));self.enums=r.seq()
        assert len(self.keys)==len(self.types) and len(set(self.keys))==len(self.keys) and self.enums[0]==""
        self.vendors=[]
        for _ in range(r.cnt()):
            v=Vendor(r.st(),r.st(),r.st(),r.st(),r.st(),r.st(),r.seq(lambda:read_model(r)),r.seq(),r.seq())
            self.vendors.append(v)
        self.groups={}
        for typ in ("process","filament","machine"):
            entries=[]
            for _ in range(r.cnt("I")):
                start=r.i; name=r.st();subpath=r.st();values={}
                for _ in range(r.cnt("I")):
                    idx=r.num("H");key=self.keys[idx];t=self.types[idx]
                    try:values[key]=decode_val(r,self,t)
                    except Exception as e:raise ValueError(f"{typ}/{name} {key} type {t} at {r.i}: {e}") from e
                entries.append(Entry(name,subpath,values,r.st(),r.seq(),r.st(),r.st(),r.st(),r.st(),r.seq(),body[start:r.i]))
            self.groups[typ]=entries
        self.errors=r.num("Q")
        if r.i!=len(body):raise ValueError(f"Trailing data: {len(body)-r.i}")

    # Serialize the cache while retaining original records where requested.
    def encode(self,raw=True):
        body=pack("I",VERSION)+st(self.name)+st(self.version)+seq(self.keys)+seq(self.types,lambda t:pack("H",t))+seq(self.enums)+seq(self.vendors,lambda v:v.encode())
        for entries in self.groups.values():
            body+=pack("I",len(entries))+b"".join(e.raw if raw and e.raw else e.encode(self) for e in entries)
        body+=pack("Q",self.errors)
        return pack("IIQI",MAGIC,VERSION,len(body),zlib.crc32(body))+body

if __name__=="__main__":
    import sys
    b=Path(sys.argv[1]).read_bytes()
    c=Cache(b)
    print(c.name,c.version,[(v.name,len(v.models)) for v in c.vendors],[(k,len(v)) for k,v in c.groups.items()],"errors",c.errors)
    assert c.encode()==b
    print("Exact binary round trip")
