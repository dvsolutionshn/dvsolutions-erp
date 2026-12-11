package com.dvsolutions.clinica_mobile

import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.provider.OpenableColumns
import java.io.File
import java.io.FileNotFoundException

/** Only read grants for a random, temporary clinical export; no path API. */
class ClinicalFileProvider : ContentProvider() {
    override fun onCreate() = true
    private fun target(uri: Uri): File {
        val context = context ?: throw FileNotFoundException()
        if (uri.authority != "${context.packageName}.clinical_files" || uri.pathSegments.size != 1 ||
            uri.query != null || uri.fragment != null) throw FileNotFoundException()
        val name = uri.lastPathSegment ?: throw FileNotFoundException()
        if (!ClinicalFilesBridge.NAME.matches(name)) throw FileNotFoundException()
        val root = ClinicalFilesBridge.directory(context).canonicalFile
        val file = File(root, name).canonicalFile
        if (file.parentFile != root || !file.isFile || file.length() > ClinicalFilesBridge.MAX_BYTES ||
            System.currentTimeMillis() - file.lastModified() > 120000) throw FileNotFoundException()
        return file
    }
    override fun getType(uri: Uri): String = ClinicalFilesBridge.MIMES[target(uri).extension] ?: "application/octet-stream"
    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        if (mode != "r") throw FileNotFoundException()
        return ParcelFileDescriptor.open(target(uri), ParcelFileDescriptor.MODE_READ_ONLY)
    }
    override fun query(uri: Uri, projection: Array<out String>?, selection: String?, selectionArgs: Array<out String>?, sortOrder: String?): Cursor {
        val file = target(uri)
        val columns = (projection ?: arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE))
            .filter { it == OpenableColumns.DISPLAY_NAME || it == OpenableColumns.SIZE }.toTypedArray()
        return MatrixCursor(columns).apply {
            addRow(columns.map { if (it == OpenableColumns.DISPLAY_NAME) "documento.${file.extension}" else file.length() })
        }
    }
    override fun insert(uri: Uri, values: ContentValues?): Uri? = throw SecurityException()
    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?): Int = throw SecurityException()
    override fun update(uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<out String>?): Int = throw SecurityException()
}
