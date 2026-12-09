// One bounded authorization worker; existing reducer and native Grant remain authority.
use liteplayer_library::Cancellation;
use crate::remote_session::ColdSource;
struct ColdRequest {
    command:Option<CommandId>,
    epoch:u64,
    source: ColdSource,
    revision: u64,
    purpose: ColdPurpose,
}
#[derive(Clone)]
enum ColdPurpose {
    Open(PendingOccurrence, ActivationCause),
    Successor(AcceptedOccurrence, crate::ActiveAuthority, bool),
}
struct ColdWorker {
    request: ColdRequest,
    cancel: Cancellation,
    join: std::thread::JoinHandle<()>,
    rx: mpsc::Receiver<Result<ResolvedLocalSource,String>>,
}
impl ApplicationOwner {
    fn cancel_cold(&mut self) {
        self.cold_request=None;
        if let Some(w)=&self.cold_worker {w.cancel.cancel();}
    }
    fn cold_tick(&mut self,c:&mut Control,hub:&mut api::Hub) {
        let completed=self.cold_worker.as_ref().and_then(|w|match w.rx.try_recv(){Ok(r)=>Some(r),Err(mpsc::TryRecvError::Disconnected)=>Some(Err("WorkerDisconnected".into())),Err(mpsc::TryRecvError::Empty)=>None});
        if let Some(result)=completed {
            let worker=self.cold_worker.take().unwrap();
            let _=worker.join.join();
            self.cold_note_source("authorization_completion",if result.is_ok(){"authorized pin"}else{"authorization rejected"},Some(&worker.request),Some(worker.cancel.cancelled()),None);
            let valid=!worker.cancel.cancelled() && !self.queue.closing && self.queue.unknown.is_none()
                && self.queue.revision==worker.request.revision
                && self.cold.get(&worker.request.source.entry.id).is_some_and(|s|s.same(&worker.request.source));
            match worker.request.purpose.clone() {
                ColdPurpose::Open(p,cause)=>{
                    let current=valid && self.queue.pending.as_ref().is_some_and(|v|v.intent==p.intent&&v.entry==p.entry);
                    if current {
                        match result {
                            Ok(source)=>{self.bound_local.insert(p.entry.id,source);self.open(c,hub,p,cause);},
                            Err(error)=>{
                                self.cold_note("authorization_rejected",&error);
                                self.queue.pending=None;
                                if let Some(id)=p.command{hub.resolve(id,CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::InvalidSource)));}
                            },
                        }
                    } else {
                        self.cold_note_source("stale_open_dropped","cancel/revision/intent/source",Some(&worker.request),Some(worker.cancel.cancelled()),None);
                        if self.queue.pending.as_ref().is_some_and(|current|current.intent==p.intent) {
                            self.queue.pending=None;
                            if let Some(id)=p.command{hub.resolve(id,CommandOutcome::Rejected(CommandRejection::Native(RuntimeError::InvalidSource)));}
                        }
                    }
                },
                ColdPurpose::Successor(expected,authority,auto)=>{
                    let current=valid && self.queue.accepted.as_ref()==Some(&expected)
                        && self.queue.pending.is_none() && self.grant.is_none()
                        && self.queue.next_candidate().as_ref()==Some(&worker.request.source.entry)
                        && c.snapshot().prepared.active==Some(authority);
                    if current {
                        match result {
                            Ok(source)=>{
                                self.next_grant=self.next_grant.checked_add(1).expect("research grant counter");
                                let id=self.next_grant;let target=source.entry.clone();
                                let result=c.prepare_successor(id,source.source(),crate::PreparationSpec{expected:authority,target:native(&target),semantics:crate::PreparationTarget::Successor,alignment:crate::AlignmentConfidence::ExactTimeline,prefill_frames:2048});
                                if result.is_ok(){
                                    self.bound_local.insert(target.id,source);
                                    self.grant=Some(Grant{id,expected,target,revision:self.queue.revision,prepared:None,plan:None,auto_commit:auto});
                                    self.cold_note("native_grant","BoundLocal/PinnedLocal");
                                }else{self.cold_note("native_rejected",&format!("{result:?}"));}
                            },
                            Err(error)=>self.cold_note("authorization_rejected",&error),
                        }
                    }else{self.cold_note_source("stale_successor_dropped","cancel/revision/accepted/epoch/next",Some(&worker.request),Some(worker.cancel.cancelled()),None);}
                },
            }
        }
        if self.cold_worker.is_none() && let Some(request)=self.cold_request.take() {
            let source=request.source.clone();let cancel=Cancellation::default();let token=cancel.clone();
            let wake=c.ingress.wake.clone();let (tx,rx)=mpsc::sync_channel(1);
            let join=std::thread::Builder::new().name("d2-authorization".into()).spawn(move||{
                let result=source.bind(&token);
                let _=tx.send(result);wake.notify();
            }).expect("research authorization worker");
            self.cold_worker=Some(ColdWorker{request,cancel,join,rx});
        }
        // FD retention follows actual live playback, pending open and native grant.
        let state=c.snapshot().state;
        let active=if matches!(state,PlaybackState::Playing|PlaybackState::Paused){self.queue.accepted.as_ref().map(|a|a.entry.id)}else{None};
        let pending=self.queue.pending.as_ref().map(|p|p.entry.id);
        let prepared=self.grant.as_ref().map(|g|g.target.id);
        let cold=&self.cold;
        self.bound_local.retain(|id,source|source.frozen.is_some()||!cold.contains_key(id)||Some(*id)==active||Some(*id)==pending||Some(*id)==prepared);
    }
    fn request_cold_successor(&mut self,c:&mut Control,auto:bool,command:Option<CommandId>)->Result<(),RuntimeError> {
        if self.grant.is_some()||self.queue.pending.is_some()||self.cold_worker.is_some()||self.cold_request.is_some(){return Err(RuntimeError::Protocol)}
        let expected=self.queue.accepted.clone().ok_or(RuntimeError::InvalidSource)?;
        let target=self.queue.next_candidate().ok_or(RuntimeError::InvalidSource)?;
        let source=self.cold.get(&target.id).filter(|s|s.entry==target).ok_or(RuntimeError::InvalidSource)?.clone();
        let authority=c.snapshot().prepared.active.ok_or(RuntimeError::Protocol)?;
        self.next_auth=self.next_auth.checked_add(1).expect("research authorization counter");
        self.cold_request=Some(ColdRequest{source,command,epoch:self.next_auth,revision:self.queue.revision,purpose:ColdPurpose::Successor(expected,authority,auto)});
        c.ingress.wake.notify();Ok(())
    }
    fn cold_note(&self,event:&str,result:&str){self.cold_note_source(event,result,None,None,None);}
    fn cold_note_binding(&self,event:&str,result:&str,entry:&QueueEntry){self.cold_note_source(event,result,None,None,Some(entry));}
    fn cold_note_source(&self,event:&str,result:&str,request:Option<&ColdRequest>,cancellation:Option<bool>,binding:Option<&QueueEntry>) {
        let request=request.or_else(||if binding.is_none(){self.cold_worker.as_ref().map(|w|&w.request)}else{None});
        let source=request.map(|r|&r.source);
        #[cfg(all(test,feature="diagnostics"))]
        if let Ok(path)=std::env::var("D2_TRACE") {
            use std::io::Write;
            let mut f=std::fs::OpenOptions::new().create(true).append(true).open(path).unwrap();
            writeln!(f,"event={event}\tqueue_revision={}\taccepted={:?}\tpending={:?}\tgrant={:?}\tactive_owner_leases={}\tworker={}\tresult={result}",self.queue.revision,self.queue.accepted.as_ref().map(|a|(a.entry.id,a.generation,a.media_epoch)),self.queue.pending.as_ref().map(|p|(p.entry.id,p.intent)),self.grant.as_ref().map(|g|(g.id,g.target.id,g.plan)),self.bound_local.len(),self.cold_worker.is_some()).unwrap();
        }
        let _=(event,result,source,request,cancellation,binding);
    }
}
