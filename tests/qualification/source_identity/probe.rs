//! Isolated FFmpeg observation hooks; never compiled into production.
#![allow(unsafe_code)]
use std::{cell::RefCell,sync::Arc};
    #[derive(Clone,Copy,Default,Debug)]
    pub struct Stats {pub bytes:u64,pub reads:u64,pub hash_wall_ns:u64,pub hash_cpu_ns:u64}
    type Hook=Arc<dyn Fn(&str,u64)+Send+Sync>;
    thread_local!{static HOOK:RefCell<Option<Hook>>=RefCell::new(None);static STATS:RefCell<Stats>=RefCell::new(Stats::default());}
    pub fn install(h:Option<Hook>){HOOK.with(|v|*v.borrow_mut()=h);STATS.with(|v|*v.borrow_mut()=Stats::default());}
    pub fn event(name:&str,value:u64){let h=HOOK.with(|v|v.borrow().clone());if let Some(h)=h{h(name,value)}}
    pub fn read(bytes:usize){STATS.with(|v|{let mut s=v.borrow_mut();s.bytes+=bytes as u64;s.reads+=1;});event("hash_read",bytes as u64)}
    pub fn cpu()->u64{let mut t=libc::timespec{tv_sec:0,tv_nsec:0};unsafe{libc::clock_gettime(libc::CLOCK_THREAD_CPUTIME_ID,&mut t)};(t.tv_sec as u64)*1_000_000_000+t.tv_nsec as u64}
    pub fn hash_end(wall:u64,cpu:u64){STATS.with(|v|{let mut s=v.borrow_mut();s.hash_wall_ns+=wall;s.hash_cpu_ns+=cpu;});}
    pub fn stats()->Stats{STATS.with(|v|*v.borrow())}
