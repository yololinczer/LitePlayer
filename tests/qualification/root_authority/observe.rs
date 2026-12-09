//! Isolated measurement only: no clocks/hooks in production artifacts.
use std::{cell::RefCell,time::Instant};
#[derive(Clone,Copy,Default,Debug)]
pub struct Stats {pub root_open:u64,pub root_validation:u64,pub traversal:u64,pub hash:u64,pub bytes:u64,pub root_opens:u64,pub hashes:u64}
thread_local! {static STATS:RefCell<Stats>=RefCell::new(Stats::default());}
pub fn reset(){STATS.with(|s|*s.borrow_mut()=Stats::default());}
pub fn stats()->Stats {STATS.with(|s|*s.borrow())}
pub fn phase(name:&str,start:Instant){let ns=start.elapsed().as_nanos() as u64;STATS.with(|s|{let mut s=s.borrow_mut();match name {"root_open"=>{s.root_open+=ns;s.root_opens+=1;},"root_validation"=>s.root_validation+=ns,"traversal"=>s.traversal+=ns,_=>{s.hash+=ns;s.hashes+=1;}}});}
pub fn read(n:usize){STATS.with(|s|s.borrow_mut().bytes+=n as u64);}
