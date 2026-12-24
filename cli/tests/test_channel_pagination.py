"""Paging must never drop hidden permissions or silently add search results."""
from PySide6.QtWidgets import QApplication
from phoeyain_cli.channel_picker import QQChannels


def test_confirmation_and_paging_preserve_full_selection():
    app=QApplication.instance() or QApplication(['test','-platform','offscreen'])
    picker=QQChannels();picker.resize(600,400);picker.show();app.processEvents();app.processEvents()
    try:
        rows=[{'id':str(123456789+i),'name':f'频道 {i}','kind':'group'} for i in range(32)]
        picker.results(rows[:2])
        assert picker.result_box.isVisible() and picker.rows()==[]
        picker.add.click();assert picker.rows()==rows[:1]
        for row in rows[1:]:picker.add_row(row)
        app.processEvents();app.processEvents()
        assert picker.page_count>1
        picker.go_page(picker.page_count-1)
        assert picker.table.item(picker.table.rowCount()-1,1).text()==rows[-1]['id']
        assert picker.rows()==rows and not picker.next.isEnabled()
        picker.table.selectRow(picker.table.rowCount()-1);picker.remove_button.click()
        assert picker.rows()==rows[:-1]
        picker.resize(600,600);app.processEvents();app.processEvents()
        assert picker.table.rowCount()<=picker.page_size
        assert picker.table.rowHeight(0)*picker.table.rowCount()<=picker.table.viewport().height()
        assert picker.rows()==rows[:-1]
        picker.query.textEdited.emit('changed')
        assert picker.result_box.isVisible() and not picker.add.isEnabled()
    finally:picker.close();picker.deleteLater();app.processEvents()
