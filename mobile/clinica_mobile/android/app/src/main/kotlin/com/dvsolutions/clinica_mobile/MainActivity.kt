package com.dvsolutions.clinica_mobile

import android.os.Build
import android.os.Bundle
import android.content.Intent
import android.view.WindowManager
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine

class MainActivity : FlutterActivity() {
    private var clinicalFiles: ClinicalFilesBridge? = null

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        clinicalFiles = ClinicalFilesBridge(this, flutterEngine.dartExecutor.binaryMessenger)
    }

    @Deprecated("Activity result bridge for the system document picker")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        clinicalFiles?.onActivityResult(requestCode, resultCode, data)
    }

    override fun onDestroy() {
        clinicalFiles?.close()
        clinicalFiles = null
        super.onDestroy()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        // Apply before Flutter creates its first clinical surface. API 33+
        // protects Overview only; intentional foreground screenshots still work.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            setRecentsScreenshotEnabled(false)
        } else {
            // Android 24-32 has no recents-only control. The conservative
            // fallback also blocks foreground screenshots, recording and casting
            // to non-secure displays; it does not request a new permission.
            window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        }
        super.onCreate(savedInstanceState)
    }
}
