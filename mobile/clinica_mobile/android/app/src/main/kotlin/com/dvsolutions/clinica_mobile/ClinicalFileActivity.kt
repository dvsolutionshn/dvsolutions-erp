package com.dvsolutions.clinica_mobile

import android.app.Activity
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.pdf.PdfRenderer
import android.os.Build
import android.os.Bundle
import android.os.ParcelFileDescriptor
import android.view.Gravity
import android.view.WindowManager
import android.widget.*
import java.io.File
import java.util.concurrent.Executors

/** Local bytes only. No web view, external URI, URL loading or editing. */
class ClinicalFileActivity : Activity() {
    private val io = Executors.newSingleThreadExecutor()
    private var renderer: PdfRenderer? = null
    private var bitmap: Bitmap? = null
    private var pageIndex = 0
    private var ticket = 0
    private lateinit var image: ImageView
    private lateinit var pageLabel: TextView
    private var video: VideoView? = null
    private var cover: TextView? = null

    override fun onCreate(state: Bundle?) {
        if (Build.VERSION.SDK_INT >= 33) setRecentsScreenshotEnabled(false)
        else window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        super.onCreate(state)
        val name = intent.getStringExtra("file") ?: ""
        val root = ClinicalFilesBridge.directory(this).canonicalFile
        val file = File(root, name).canonicalFile
        if (!ClinicalFilesBridge.NAME.matches(name) || file.parentFile != root || !file.isFile || file.length() > ClinicalFilesBridge.MAX_BYTES) {
            finish(); return
        }
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.rgb(242, 247, 249))
            setPadding(16, 32, 16, 16)
        }
        val close = Button(this).apply { text = "Cerrar documento"; setOnClickListener { finish() } }
        layout.addView(close)
        pageLabel = TextView(this).apply { gravity = Gravity.CENTER; setTextColor(Color.rgb(19, 52, 70)); text = "Documento clínico" }
        layout.addView(pageLabel)
        image = ImageView(this).apply { adjustViewBounds = true; scaleType = ImageView.ScaleType.FIT_CENTER }
        val scroll = ScrollView(this).apply { addView(image) }
        layout.addView(scroll, LinearLayout.LayoutParams(-1, 0, 1f))
        setContentView(layout)
        val mime = intent.getStringExtra("mime") ?: ""
        if (mime == "application/pdf" && file.extension == "pdf") {
            val controls = LinearLayout(this)
            listOf("Anterior" to -1, "Siguiente" to 1).forEach { (label, delta) ->
                controls.addView(Button(this).apply { text = label; setOnClickListener { render(pageIndex + delta) } }, LinearLayout.LayoutParams(0, -2, 1f))
            }
            layout.addView(controls)
            io.execute {
                try {
                    renderer = PdfRenderer(ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY))
                    runOnUiThread { if (!isDestroyed) render(0) }
                } catch (_: Exception) { failure() }
            }
        } else if (mime.startsWith("image/")) {
            io.execute {
                try {
                    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                    BitmapFactory.decodeFile(file.path, bounds)
                    if (bounds.outWidth <= 0 || bounds.outHeight <= 0) throw IllegalStateException()
                    var scale = 1
                    while (bounds.outWidth / scale > 2048 || bounds.outHeight / scale > 2048) scale *= 2
                    val decoded = BitmapFactory.decodeFile(file.path, BitmapFactory.Options().apply { inSampleSize = scale }) ?: throw IllegalStateException()
                    runOnUiThread { if (isDestroyed) decoded.recycle() else { bitmap = decoded; image.setImageBitmap(decoded) } }
                } catch (_: Exception) { failure() }
            }
        } else if (mime.startsWith("video/")) {
            layout.removeView(scroll)
            video = VideoView(this).also {
                it.setVideoPath(file.path)
                it.setMediaController(MediaController(this))
                it.setOnErrorListener { _, _, _ -> failure(); true }
                layout.addView(it, 2, LinearLayout.LayoutParams(-1, 0, 1f))
            }
        } else failure()
    }

    private fun render(requested: Int) {
        val current = renderer ?: return
        if (requested !in 0 until current.pageCount) return
        pageIndex = requested
        val currentTicket = ++ticket
        io.execute {
            try {
                val page = current.openPage(requested)
                val width = resources.displayMetrics.widthPixels.coerceIn(320, 1440)
                val height = (page.height.toDouble() / page.width.coerceAtLeast(1) * width).toInt().coerceIn(1, 4096)
                val rendered = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
                try { rendered.eraseColor(Color.WHITE); page.render(rendered, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY) }
                finally { page.close() }
                runOnUiThread {
                    if (isDestroyed || currentTicket != ticket) rendered.recycle()
                    else { image.setImageBitmap(rendered); bitmap?.recycle(); bitmap = rendered; pageLabel.text = "Página ${requested + 1} de ${current.pageCount}" }
                }
            } catch (_: Exception) { failure() }
        }
    }
    private fun failure() = runOnUiThread { if (!isDestroyed) pageLabel.text = "No se pudo mostrar este archivo. El original se conserva." }
    override fun onPause() {
        video?.pause()
        cover = TextView(this).apply {
            text = "Clínica"; textSize = 24f; gravity = Gravity.CENTER
            setTextColor(Color.rgb(19, 52, 70)); setBackgroundColor(Color.rgb(242, 247, 249))
        }.also { addContentView(it, android.view.ViewGroup.LayoutParams(-1, -1)) }
        super.onPause()
    }
    override fun onResume() {
        super.onResume(); (cover?.parent as? android.view.ViewGroup)?.removeView(cover); cover = null
    }
    override fun onDestroy() {
        ticket++
        video?.stopPlayback()
        if (::image.isInitialized) image.setImageDrawable(null)
        bitmap?.recycle(); bitmap = null
        io.execute { try { renderer?.close() } catch (_: Exception) {} }
        io.shutdown()
        super.onDestroy()
    }
}
