// Isolated unit tests of the existing remote request authority, no live secrets.
#[cfg(test)]
mod d1_remote_negative {
 use super::*;
 use liteplayer_http::{AuthorizedRemoteRequest as A,RemoteAccessPolicy as P,RemoteEntityEvidence as E,HttpSourceRequest as R};
 fn request(token:&str)->R {R::new("http://127.0.0.1:9876/media?fixture=public").unwrap().with_headers(&[("authorization".into(),format!("Bearer {token}"))]).unwrap()}
 #[test]
 fn d1_remote_authority_cannot_be_replaced_by_url_or_reconstructed_credentials() {
  let a=A::new(request("owned-fixture-secret-a"),P::OwnedLoopback).unwrap().with_entity(E{strong_etag:"\"fixture-v1\"".into(),length:100}).unwrap();
  assert!(a.equivalent(&a.clone()));let b=A::new(request("owned-fixture-secret-b"),P::OwnedLoopback).unwrap().with_entity(E{strong_etag:"\"fixture-v1\"".into(),length:100}).unwrap();assert!(!a.equivalent(&b));
  assert!(a.clone().with_refresh(request("owned-fixture-secret-b")).is_ok());assert!(a.clone().with_refresh(R::new("http://127.0.0.1:9876/other").unwrap()).is_err());
  assert!(a.clone().with_entity(E{strong_etag:"W/\"weak\"".into(),length:100}).is_err());assert!(a.clone().with_entity(E{strong_etag:"\"ok\"".into(),length:0}).is_err());
  let debug=format!("{a:?}");for secret in ["owned-fixture-secret-a","127.0.0.1","fixture-v1"]{assert!(!debug.contains(secret));}
  assert!(A::new(R::new("http://10.0.0.1/media").unwrap(),P::OwnedLoopback).is_err());assert!(A::new(R::new("https://127.0.0.1/media").unwrap(),P::TrustedHttpsOrigin).is_err());assert!(R::new("https://user:password@example.com/media").is_err());
  assert!(request("a").with_headers(&[("Range".into(),"bytes=0-".into())]).is_err());
  let oversized=request("a").with_headers(&[("x-fixture".into(),"x".repeat(5000))]).unwrap();assert!(A::new(oversized,P::OwnedLoopback).is_err());
  let observed=a.transport().observer().snapshot();assert!(observed.is_none(),"constructing request must not start transport");
 }
}
