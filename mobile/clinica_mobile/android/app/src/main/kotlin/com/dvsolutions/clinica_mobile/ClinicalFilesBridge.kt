package com.dvsolutions.clinica_mobile

import android.app.Activity
import android.content.ClipData
import android.content.Intent
import android.net.Uri
import android.provider.OpenableColumns
import android.os.Handler
import android.os.Looper
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.UUID
import java.util.concurrent.Executors

/** No URL, bearer, original path, broad storage permission or persistent grant. */
class ClinicalFilesBridge(private val activity: Activity, messenger: BinaryMessenger) {
    private val channel = MethodChannel(messenger, "clinica/native_files")
    private val io = Executors.newSingleThreadExecutor()
    private var pending: MethodChannel.Result? = null
    private var epoch = 0
    private var mode = ""
    private var requestCode = -1
    private var limit = MAX_BYTES
    private var extensions = emptySet<String>()
    private var temporary: File? = null
    private var shared: Uri? = null
    private val exports = mutableMapOf<Uri, File>()
    private val cleanup = Handler(Looper.getMainLooper())

    init {
        purge()
        channel.setMethodCallHandler(::handle)
    }

    private fun handle(call: MethodCall, result: MethodChannel.Result) {
        if (call.method == "clear") { cancel(call.argument<Boolean>("preserveExports") == true); result.success(null); return }
        if (pending != null) { result.error("busy", null, null); return }
        if (call.method !in setOf("pick", "view", "share")) { result.notImplemented(); return }
        if (call.method == "share" && (exports.size >= 4 || exports.values.sumOf { it.length() } > 32L * 1024 * 1024)) {
            result.error("busy", null, null); return
        }
        pending = result
        mode = call.method
        val ticket = ++epoch
        requestCode = 1000 + (ticket % 20000) * 3 + when (mode) { "pick" -> 0; "view" -> 1; else -> 2 }
        if (mode == "pick") {
            val allowed = call.argument<List<String>>("extensions")?.toSet() ?: emptySet()
            val cap = call.argument<Number>("maxBytes")?.toInt() ?: 0
            if (allowed.isEmpty() || allowed.any { !MIMES.containsKey(it) } || cap !in 1..MAX_BYTES) {
                finish(error = "unsupported"); return
            }
            extensions = allowed
            limit = cap
            try {
                val types = allowed.mapNotNull { MIMES[it] }.distinct().toTypedArray()
                val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = if (types.size == 1) types[0] else "*/*"
                    putExtra(Intent.EXTRA_MIME_TYPES, types)
                    putExtra(Intent.EXTRA_ALLOW_MULTIPLE, false)
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                activity.startActivityForResult(intent, requestCode)
            } catch (_: Exception) { finish(error = "unavailable") }
            return
        }
        val bytes = call.argument<ByteArray>("bytes")
        val name = call.argument<String>("name") ?: ""
        val mime = call.argument<String>("mime") ?: ""
        val ext = name.substringAfterLast('.', "").lowercase()
        if (bytes == null || bytes.isEmpty() || name.length > 255 ||
            name.any { it == '/' || it == '\\' || it.code < 32 } || MIMES[ext] != mime) {
            finish(error = "unsupported"); return
        }
        if (bytes.size > MAX_BYTES) { finish(error = "too_large"); return }
        // Word files can be explicitly exported, never silently opened in a browser.
        if (mode == "view" && ext in setOf("doc", "docx")) { finish(error = "unsupported"); return }
        val action = mode
        io.execute {
            var created: File? = null
            try {
                val dir = directory(activity)
                if (!dir.exists() && !dir.mkdirs()) throw IllegalStateException()
                val file = File(dir, "${UUID.randomUUID()}.$ext")
                if (!file.createNewFile()) throw IllegalStateException()
                created = file
                file.outputStream().use { it.write(bytes) }
                activity.runOnUiThread {
                    if (ticket != epoch) { file.delete(); return@runOnUiThread }
                    temporary = file
                    try {
                        if (action == "view") {
                            activity.startActivityForResult(Intent(activity, ClinicalFileActivity::class.java)
                                .putExtra("file", file.name).putExtra("mime", mime), requestCode)
                        } else {
                            val uri = Uri.Builder().scheme("content")
                                .authority("${activity.packageName}.clinical_files").appendPath(file.name).build()
                            shared = uri
                            val send = Intent(Intent.ACTION_SEND).apply {
                                type = mime
                                putExtra(Intent.EXTRA_STREAM, uri)
                                clipData = ClipData.newRawUri("Documento clínico", uri)
                                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                            }
                            activity.startActivityForResult(Intent.createChooser(send, "Compartir documento"), requestCode)
                        }
                    } catch (_: Exception) { finish(error = "unavailable") }
                }
            } catch (_: Exception) {
                created?.delete()
                activity.runOnUiThread { if (ticket == epoch) finish(error = "unavailable") }
            }
        }
    }

    fun onActivityResult(code: Int, resultCode: Int, data: Intent?) {
        if (code != requestCode || pending == null) return
        if (mode != "pick") { finish(); return }
        if (resultCode != Activity.RESULT_OK || data?.data == null) { finish(); return }
        val uri = data.data!!
        val ticket = epoch
        val cap = limit
        val allowed = extensions
        io.execute {
            try {
                var name = ""
                var size: Long? = null
                activity.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use {
                    if (it.moveToFirst()) {
                        val ni = it.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                        val si = it.getColumnIndex(OpenableColumns.SIZE)
                        if (ni >= 0) name = it.getString(ni) ?: ""
                        if (si >= 0 && !it.isNull(si)) size = it.getLong(si)
                    }
                }
                val ext = name.substringAfterLast('.', "").lowercase()
                if (name.isEmpty() || name.length > 255 || name.any { it == '/' || it == '\\' || it.code < 32 } || ext !in allowed) {
                    activity.runOnUiThread { if (ticket == epoch) finish(error = "unsupported") }; return@execute
                }
                if (size != null && size!! > cap) {
                    activity.runOnUiThread { if (ticket == epoch) finish(error = "too_large") }; return@execute
                }
                val buffer = ByteArrayOutputStream()
                activity.contentResolver.openInputStream(uri)?.use { stream ->
                    val chunk = ByteArray(65536)
                    while (true) {
                        val count = stream.read(chunk)
                        if (count < 0) break
                        if (buffer.size() + count > cap) throw FileTooLarge()
                        buffer.write(chunk, 0, count)
                    }
                } ?: throw IllegalStateException()
                val bytes = buffer.toByteArray()
                if (bytes.isEmpty()) throw IllegalStateException()
                activity.runOnUiThread {
                    if (ticket != epoch) { bytes.fill(0); return@runOnUiThread }
                    finish(value = mapOf("name" to name, "mime" to MIMES[ext], "bytes" to bytes))
                }
            } catch (_: FileTooLarge) {
                activity.runOnUiThread { if (ticket == epoch) finish(error = "too_large") }
            } catch (_: Exception) {
                activity.runOnUiThread { if (ticket == epoch) finish(error = "unavailable") }
            }
        }
    }

    private class FileTooLarge : Exception()
    private fun finish(value: Any? = null, error: String? = null) {
        val callback = pending
        val retain = mode == "share" && error == null && temporary != null && shared != null
        pending = null
        mode = ""
        requestCode = -1
        if (retain) {
            // Chooser result is not delivery confirmation. Give a receiver a
            // bounded read window; revoke on expiry or an explicit scope reset.
            val uri = shared!!
            val file = temporary!!
            exports[uri] = file
            cleanup.postDelayed({ revokeExport(uri) }, 120000)
        } else {
            temporary?.delete()
            shared?.let { activity.revokeUriPermission(it, Intent.FLAG_GRANT_READ_URI_PERMISSION) }
        }
        temporary = null
        shared = null
        if (error == null) callback?.success(value) else callback?.error(error, null, null)
    }
    private fun revokeExport(uri: Uri) {
        exports.remove(uri)?.delete()
        activity.revokeUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }
    private fun cancel(preserveExports: Boolean = false) {
        epoch++
        if (pending != null) {
            try {
                if (requestCode >= 0) activity.finishActivity(requestCode)
            } catch (_: Exception) { /* No raw platform diagnostics. */ }
        }
        finish(error = "cancelled")
        if (!preserveExports) exports.keys.toList().forEach { revokeExport(it) }
        purge()
    }
    private fun purge() {
        // Only a fixed app-private directory and random bridge-owned names.
        directory(activity).listFiles()?.filter { NAME.matches(it.name) && it.isFile && it !in exports.values }?.forEach { it.delete() }
    }
    fun close() { cancel(); channel.setMethodCallHandler(null); io.shutdownNow() }

    companion object {
        const val MAX_BYTES = 32 * 1024 * 1024
        val NAME = Regex("[a-f0-9-]{36}\\.(pdf|jpg|jpeg|png|webp|mp4|mov|webm|avi|doc|docx)")
        fun directory(context: android.content.Context) = File(context.cacheDir, "clinical_transient")
        val MIMES = mapOf("pdf" to "application/pdf", "jpg" to "image/jpeg", "jpeg" to "image/jpeg",
            "png" to "image/png", "webp" to "image/webp", "mp4" to "video/mp4", "mov" to "video/quicktime",
            "webm" to "video/webm", "avi" to "video/x-msvideo", "doc" to "application/msword",
            "docx" to "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    }
}
