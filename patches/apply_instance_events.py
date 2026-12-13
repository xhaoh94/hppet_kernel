#!/usr/bin/env python3
"""Patch EasyTier's FFI/JNI crates with an optional instance event callback.

The patch is applied to the EasyTier source tree checked out by the
``Build EasyTier JNI`` workflow. It does not modify EasyTier's core crates:

* ``easytier-ffi`` gets two extra C ABI functions that subscribe to the
  public ``subscribe_native_instance_event`` API and forward selected
  ``GlobalCtxEvent`` values to a caller-provided callback.
* ``easytier-android-jni`` gets a Java callback object and the matching JNI
  entry points.

Older EasyTier releases (v2.6.x) do not have the event API; the workflow
skips this patch for them and the app falls back to polling.
"""

from __future__ import annotations

import sys
from pathlib import Path

FfiEvents = r'''
//! Optional FFI bridge for EasyTier's native instance event bus.
//!
//! This module is added by hppet's build workflow. It only uses public
//! EasyTier APIs and keeps the event forwarding in the FFI wrapper layer.

use std::{
    collections::HashSet,
    ffi::{CStr, CString, c_char, c_int, c_void},
    sync::Mutex,
};

use easytier::{
    common::global_ctx::GlobalCtxEvent,
    instance::factory::subscribe_native_instance_event,
};
use once_cell::sync::Lazy;
use tokio::sync::broadcast::error::RecvError;
use uuid::Uuid;

use crate::state::{ffi_context, resolve_instance_id_by_name};

/// C callback used for instance events.
///
/// `instance_name` and `event_kind` are valid only for the duration of the
/// callback. `user_data` is the pointer supplied to
/// `set_instance_event_callback`.
pub type InstanceEventCallback =
    unsafe extern "C" fn(instance_name: *const c_char, event_kind: *const c_char, user_data: *mut c_void);

struct CallbackEntry {
    callback: InstanceEventCallback,
    user_data: usize,
}

static EVENT_CALLBACK: Lazy<Mutex<Option<CallbackEntry>>> = Lazy::new(|| Mutex::new(None));
static SUBSCRIBED: Lazy<Mutex<HashSet<Uuid>>> = Lazy::new(|| Mutex::new(HashSet::new()));

fn event_kind(event: &GlobalCtxEvent) -> Option<&'static str> {
    use GlobalCtxEvent::*;
    match event {
        PeerAdded(_) | PeerRemoved(_) | PeerConnAdded(_) | PeerConnRemoved(_) => {
            Some("peers_changed")
        }
        DhcpIpv4Changed(_, _)
        | DhcpIpv4Conflicted(_)
        | DhcpIpv6Changed(_, _)
        | DhcpIpv6Conflicted(_) => Some("dhcp_ip_changed"),
        ProxyCidrsUpdated(_, _) | PublicIpv6Changed(_, _) | PublicIpv6RoutesUpdated(_, _) => {
            Some("proxy_cidrs_updated")
        }
        _ => None,
    }
}

pub(crate) unsafe fn set_callback(
    callback: Option<InstanceEventCallback>,
    user_data: *mut c_void,
) -> c_int {
    let mut guard = match EVENT_CALLBACK.lock() {
        Ok(guard) => guard,
        Err(_) => return -1,
    };
    *guard = callback.map(|callback| CallbackEntry {
        callback,
        user_data: user_data as usize,
    });
    0
}

fn emit_event(name: &str, kind: &str) {
    let entry = match EVENT_CALLBACK.lock() {
        Ok(guard) => guard
            .as_ref()
            .map(|entry| (entry.callback, entry.user_data)),
        Err(_) => None,
    };
    let Some((callback, user_data)) = entry else {
        return;
    };
    let Ok(name_c) = CString::new(name) else {
        return;
    };
    let Ok(kind_c) = CString::new(kind) else {
        return;
    };
    unsafe {
        callback(name_c.as_ptr(), kind_c.as_ptr(), user_data as *mut c_void);
    }
}

pub(crate) unsafe fn subscribe(inst_name: *const c_char) -> c_int {
    if inst_name.is_null() {
        return -1;
    }
    let name = match unsafe { CStr::from_ptr(inst_name) }.to_str() {
        Ok(name) => name.to_owned(),
        Err(_) => return -1,
    };
    let instance_id = match resolve_instance_id_by_name(&name) {
        Ok(Some(instance_id)) => instance_id,
        Ok(None) => return -1,
        Err(_) => return -1,
    };

    {
        let mut subscribed = match SUBSCRIBED.lock() {
            Ok(guard) => guard,
            Err(_) => return -1,
        };
        if !subscribed.insert(instance_id) {
            return 0;
        }
    }

    let Some(instance) = ffi_context().manager.instance(instance_id) else {
        if let Ok(mut subscribed) = SUBSCRIBED.lock() {
            subscribed.remove(&instance_id);
        }
        return -1;
    };
    let Some(mut receiver) = subscribe_native_instance_event(&instance) else {
        if let Ok(mut subscribed) = SUBSCRIBED.lock() {
            subscribed.remove(&instance_id);
        }
        return -1;
    };

    ffi_context().runtime.handle().spawn(async move {
        loop {
            match receiver.recv().await {
                Ok(event) => {
                    if let Some(kind) = event_kind(&event) {
                        emit_event(&name, kind);
                    }
                }
                Err(RecvError::Closed) => break,
                // 事件总线丢弃了旧事件，通知上层做一次全量同步。
                Err(RecvError::Lagged(_)) => emit_event(&name, "event_lagged"),
            }
        }
        if let Ok(mut subscribed) = SUBSCRIBED.lock() {
            subscribed.remove(&instance_id);
        }
    });

    0
}
'''

FfiApi = r'''

/// Register a callback for native instance events.
///
/// The callback receives an instance name and one of:
/// `proxy_cidrs_updated`, `dhcp_ip_changed`, `peers_changed`,
/// or `event_lagged` (event bus dropped old events; resync once).
/// Pass `None` / a null pointer to disable forwarding.
#[cfg_attr(feature = "c-abi", unsafe(no_mangle))]
pub unsafe extern "C" fn set_instance_event_callback(
    callback: Option<InstanceEventCallback>,
    user_data: *mut c_void,
) -> c_int {
    unsafe { instance_events::set_callback(callback, user_data) }
}

/// Subscribe the registered callback to one named instance's event bus.
///
/// Returns 0 on success (including an already subscribed instance), or -1
/// when the instance does not exist or the runtime event bus is unavailable.
#[cfg_attr(feature = "c-abi", unsafe(no_mangle))]
pub unsafe extern "C" fn subscribe_instance_events(inst_name: *const c_char) -> c_int {
    unsafe { instance_events::subscribe(inst_name) }
}
'''

JniEvents = r'''
//! JNI bridge for optional EasyTier instance events.
//!
//! Added by hppet's build workflow. The Java side installs a callback with
//! `EasyTierJNI.setInstanceEventCallback(...)` and subscribes a running
//! instance with `EasyTierJNI.subscribeInstanceEvents(...)`.

use std::{
    ffi::{CStr, c_char, c_void},
    sync::{Arc, Mutex},
};

use jni::{
    JNIEnv,
    objects::{GlobalRef, JObject, JString, JValue},
    sys::jint,
};
use once_cell::sync::Lazy;

use crate::{error, strings::jstring_to_cstring};

pub(crate) struct JniInstanceEventCallback {
    java_vm: jni::JavaVM,
    callback: GlobalRef,
}

static INSTANCE_EVENT_CALLBACK: Lazy<Mutex<Option<Arc<JniInstanceEventCallback>>>> =
    Lazy::new(|| Mutex::new(None));

pub(crate) fn set_callback_jni(env: &mut JNIEnv, callback: JObject) -> jint {
    if callback.is_null() {
        // Keep the previous Arc alive until the FFI side has dropped the pointer.
        let previous = match INSTANCE_EVENT_CALLBACK.lock() {
            Ok(mut guard) => guard.take(),
            Err(_) => None,
        };
        let result =
            unsafe { easytier_ffi::set_instance_event_callback(None, std::ptr::null_mut()) };
        drop(previous);
        return result;
    }

    let java_vm = match env.get_java_vm() {
        Ok(vm) => vm,
        Err(e) => {
            error::set_callback_error(format!("Failed to get JavaVM: {:?}", e));
            return -1;
        }
    };
    let global = match env.new_global_ref(&callback) {
        Ok(value) => value,
        Err(e) => {
            error::set_callback_error(format!(
                "Failed to create instance event callback global ref: {:?}",
                e
            ));
            return -1;
        }
    };
    let entry = Arc::new(JniInstanceEventCallback {
        java_vm,
        callback: global,
    });
    let user_data = Arc::as_ptr(&entry) as *mut c_void;
    let previous = match INSTANCE_EVENT_CALLBACK.lock() {
        Ok(mut guard) => guard.replace(entry),
        Err(e) => {
            error::set_callback_error(format!("Failed to store instance event callback: {e}"));
            return -1;
        }
    };
    let result = unsafe { easytier_ffi::set_instance_event_callback(Some(instance_event_callback), user_data) };
    // The old Arc must stay alive until the FFI callback no longer points at it.
    drop(previous);
    result
}

pub(crate) fn subscribe_jni(env: &mut JNIEnv, instance_name: JString) -> jint {
    let name = match jstring_to_cstring(env, &instance_name) {
        Ok(value) => value,
        Err(e) => {
            error::set_callback_error(e);
            return -1;
        }
    };
    unsafe { easytier_ffi::subscribe_instance_events(name.as_ptr()) }
}

impl JniInstanceEventCallback {
    fn on_event(&self, instance_name: *const c_char, event_kind: *const c_char) -> Result<(), String> {
        let instance_name = unsafe { CStr::from_ptr(instance_name) }
            .to_str()
            .map_err(|e| format!("Invalid instance name: {e:?}"))?;
        let event_kind = unsafe { CStr::from_ptr(event_kind) }
            .to_str()
            .map_err(|e| format!("Invalid instance event: {e:?}"))?;
        let mut env = self
            .java_vm
            .attach_current_thread()
            .map_err(|e| format!("Failed to attach instance event thread: {e:?}"))?;
        let name = env
            .new_string(instance_name)
            .map_err(|e| format!("Failed to create instance name string: {e:?}"))?;
        let kind = env
            .new_string(event_kind)
            .map_err(|e| format!("Failed to create instance event string: {e:?}"))?;
        env.call_method(
            self.callback.as_obj(),
            "onEvent",
            "(Ljava/lang/String;Ljava/lang/String;)V",
            &[JValue::from(&name), JValue::from(&kind)],
        )
        .map_err(|e| format!("Failed to call instance event callback: {e:?}"))?;
        Ok(())
    }
}

unsafe extern "C" fn instance_event_callback(
    instance_name: *const c_char,
    event_kind: *const c_char,
    user_data: *mut c_void,
) {
    if instance_name.is_null() || event_kind.is_null() || user_data.is_null() {
        return;
    }
    let callback = unsafe { &*(user_data as *const JniInstanceEventCallback) };
    if let Err(e) = callback.on_event(instance_name, event_kind) {
        log::error!("instance event callback failed: {e}");
    }
}
'''

JniApi = r'''

/// Set the Java callback for native instance events.
///
/// Java signature:
/// `EasyTierJNI.setInstanceEventCallback(callback: InstanceEventCallback?): Int`
#[unsafe(no_mangle)]
pub extern "system" fn Java_com_easytier_jni_EasyTierJNI_setInstanceEventCallback(
    mut env: JNIEnv,
    _class: JClass,
    callback: JObject,
) -> jint {
    logger::init();
    instance_events::set_callback_jni(&mut env, callback)
}

/// Subscribe the Java callback to one running instance.
///
/// Java signature:
/// `EasyTierJNI.subscribeInstanceEvents(instanceName: String): Int`
#[unsafe(no_mangle)]
pub extern "system" fn Java_com_easytier_jni_EasyTierJNI_subscribeInstanceEvents(
    mut env: JNIEnv,
    _class: JClass,
    instance_name: JString,
) -> jint {
    logger::init();
    instance_events::subscribe_jni(&mut env, instance_name)
}
'''


def replace_once(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    if new in text:
        return
    if old not in text:
        raise SystemExit(f"patch anchor not found in {path}: {old!r}")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def main() -> None:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    ffi_dir = root / "easytier-contrib" / "easytier-ffi"
    jni_dir = root / "easytier-contrib" / "easytier-android-jni"

    ffi_lib = ffi_dir / "src" / "lib.rs"
    jni_lib = jni_dir / "src" / "lib.rs"
    if not ffi_lib.is_file() or not jni_lib.is_file():
        raise SystemExit(f"EasyTier FFI/JNI sources not found under {root}")

    ffi_events = ffi_dir / "src" / "instance_events.rs"
    if not ffi_events.exists():
        ffi_events.write_text(FfiEvents, encoding="utf-8")

    jni_events = jni_dir / "src" / "instance_events.rs"
    if not jni_events.exists():
        jni_events.write_text(JniEvents, encoding="utf-8")

    replace_once(ffi_lib, "mod instance_api;\n", "mod instance_api;\nmod instance_events;\n")
    replace_once(
        ffi_lib,
        "pub use types::{\n    ConfigServerEventCallback, DataPlaneCompletion, DataPlaneSocketAddr, KeyValuePair,\n};\n",
        "pub use types::{\n    ConfigServerEventCallback, DataPlaneCompletion, DataPlaneSocketAddr, KeyValuePair,\n};\npub use instance_events::InstanceEventCallback;\n",
    )
    ffi_text = ffi_lib.read_text(encoding="utf-8")
    if "set_instance_event_callback" not in ffi_text:
        ffi_lib.write_text(ffi_text + FfiApi, encoding="utf-8")

    replace_once(jni_lib, "mod error;\n", "mod error;\nmod instance_events;\n")
    jni_text = jni_lib.read_text(encoding="utf-8")
    if "setInstanceEventCallback" not in jni_text:
        jni_lib.write_text(jni_text + JniApi, encoding="utf-8")

    print("instance event callback patch applied")


if __name__ == "__main__":
    main()