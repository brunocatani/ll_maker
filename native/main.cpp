#include <QtWidgets>
#include <QLocalServer>
#include <QLocalSocket>
#include <functional>
#include <windows.h>

static QString injectedLibrary()
{
    const auto module = GetModuleHandleW(L"usvfs_x64.dll");
    if (!module) return {};
    wchar_t path[32768]{};
    const auto size = GetModuleFileNameW(module, path, 32768);
    return size && size < 32768 ? QString::fromWCharArray(path, int(size)) : QString();
}

class Window final : public QMainWindow
{
    using Reply = std::function<void(const QJsonObject&)>;
    QProcess worker;
    HANDLE job = nullptr;
    QLocalServer control;
    QHash<int, Reply> pending;
    QByteArray incoming;
    int nextId = 0, revision = 0, recordRevision = 0, previewRevision = 0, offset = 0, lastTab = 0;
    bool ready = false, localDirty = false, unsaved = false, rendering = false, closing = false;
    QString root, sessionFile, token, library, selected;
    QJsonObject state, detail, draft, preview;
    QTabWidget *tabs, *recordTabs;
    QLineEdit *search;
    QListWidget *catalog;
    QLabel *profile, *status, *count, *recordTitle, *recordInfo, *notice;
    QProgressBar *progress;
    QPushButton *previous, *next, *apply, *exportButton;
    QTableWidget *entries, *history, *plugins;
    QTreeWidget *usage, *scripts, *patchLists;
    QCheckBox *allLevels, *eachItem, *useAll;
    QSpinBox *chance, *level;
    QPlainTextEdit *eligible, *before, *after, *diagnostics;
    QAction *saveAction, *loadAction, *undoAction, *refreshAction, *cancelAction;

    void send(const QString& op, const QJsonObject& args, Reply reply)
    {
        if (worker.state() != QProcess::Running) {
            reply(QJsonObject{{"error", "LL Maker's parser is not running."}});
            return;
        }
        const int id = ++nextId;
        pending.insert(id, std::move(reply));
        worker.write(QJsonDocument(QJsonObject{{"id", id}, {"op", op}, {"args", args}}).toJson(QJsonDocument::Compact) + '\n');
    }

    void request(const QString& op, QJsonObject args, std::function<void(QJsonObject)> success = {})
    {
        send(op, args, [this, success](const QJsonObject& response) {
            if (response.contains("error")) {
                notice->setText(response["error"].toString());
                notice->show();
                return;
            }
            notice->hide();
            if (success) success(response["result"].toObject());
        });
    }

    static QTableWidget* table(const QStringList& headers)
    {
        auto* value = new QTableWidget;
        value->setColumnCount(headers.size());
        value->setHorizontalHeaderLabels(headers);
        value->setSelectionBehavior(QAbstractItemView::SelectRows);
        value->setSelectionMode(QAbstractItemView::SingleSelection);
        value->setAlternatingRowColors(true);
        value->verticalHeader()->hide();
        value->horizontalHeader()->setStretchLastSection(true);
        value->setEditTriggers(QAbstractItemView::NoEditTriggers);
        return value;
    }

    static void cell(QTableWidget* table, int row, int column, const QString& text)
    {
        table->setItem(row, column, new QTableWidgetItem(text));
    }

    static QPlainTextEdit* textBox()
    {
        auto* box = new QPlainTextEdit;
        box->setReadOnly(true);
        return box;
    }

    static QPushButton* button(QHBoxLayout* row, const QString& text, std::function<void()> handler)
    {
        auto* item = new QPushButton(text);
        row->addWidget(item);
        QObject::connect(item, &QPushButton::clicked, item, std::move(handler));
        return item;
    }

    bool leaveEditor()
    {
        if (!localDirty) return true;
        if (QMessageBox::question(this, "Unapplied edits", "Discard the unapplied edits in this record?", QMessageBox::Discard | QMessageBox::Cancel, QMessageBox::Cancel) != QMessageBox::Discard) return false;
        localDirty = false;
        return true;
    }

    void edited()
    {
        if (!rendering) { localDirty = true; apply->setEnabled(true); }
    }

    QString name(const QString& key) const
    {
        const auto refs = detail["references"].toObject();
        return refs[key].toObject()["name"].toString(key);
    }

    void setState(const QJsonObject& value)
    {
        const bool wasReady = ready;
        const int oldRevision = revision;
        state = value;
        revision = value["revision"].toInt();
        const auto task = value["status"].toObject();
        ready = task["phase"].toString() == "ready";
        const auto context = value["context"].toObject();
        profile->setText(context.isEmpty() ? "MO2 profile: loading" : QString("%1 — %2").arg(context["profile"].toString(), context["instance"].toString()));
        setWindowTitle(context.isEmpty() ? "LL Maker" : "LL Maker — " + context["profile"].toString());
        status->setText(task["message"].toString());
        const bool scanning = task["phase"].toString() == "scanning";
        progress->setVisible(scanning);
        progress->setRange(0, task["total"].toInt());
        progress->setValue(task["done"].toInt());
        cancelAction->setEnabled(scanning);
        for (auto* action : {saveAction, loadAction, undoAction, refreshAction}) action->setEnabled(ready);
        if (task["phase"].toString() == "error") { notice->setText(task["message"].toString()); notice->show(); }
        tabs->setTabText(2, QString("Patch (%1)").arg(value["changed"].toInt()));
        if (ready && !wasReady) {
            catalog->clear(); selected.clear(); localDirty = false; offset = 0;
            loadCatalog();
            const auto rows = value["plugins"].toArray();
            plugins->setRowCount(rows.size());
            for (int i = 0; i < rows.size(); ++i) {
                const auto row = rows[i].toObject();
                cell(plugins, i, 0, QString::number(i)); cell(plugins, i, 1, row["name"].toString());
                cell(plugins, i, 2, row["light"].toBool() ? "Light" : "Full"); cell(plugins, i, 3, row["path"].toString());
            }
            plugins->resizeColumnsToContents();
            QStringList notes{value["coverage"].toString()};
            for (const auto& issue : value["issues"].toArray()) notes << issue.toObject()["record"].toString() + ": " + issue.toObject()["message"].toString();
            diagnostics->setPlainText(notes.join("\n\n"));
        }
        if (ready && wasReady && oldRevision != revision && !localDirty && !selected.isEmpty()) loadRecord(selected, true);
        if (ready && tabs->currentIndex() == 2 && oldRevision != revision) loadPreview();
        if (ready && value["changed"].toInt() > 0 && oldRevision != revision) unsaved = true;
        if (!value["changed"].toInt()) unsaved = false;
    }

    void loadCatalog()
    {
        if (!ready) return;
        const QString kind = tabs->currentIndex() == 1 ? "LVLI" : "WEAP";
        request("catalog", {{"kind", kind}, {"query", search->text()}, {"offset", offset}}, [this, kind](const QJsonObject& result) {
            if ((tabs->currentIndex() == 1 ? "LVLI" : "WEAP") != kind) return;
            const QSignalBlocker block(catalog);
            catalog->clear();
            for (const auto& value : result["items"].toArray()) {
                const auto row = value.toObject();
                auto* item = new QListWidgetItem(row["name"].toString() + "\n" + row["winner"].toString(), catalog);
                item->setData(Qt::UserRole, row["key"]);
                item->setToolTip(QString("%1\n%2 direct references; %3 versions; %4 script properties").arg(row["key"].toString()).arg(row["parents"].toInt()).arg(row["overrides"].toInt()).arg(row["scripts"].toInt()));
                if (row["key"].toString() == selected) catalog->setCurrentItem(item);
            }
            const int total = result["total"].toInt();
            count->setText(QString("%1 records · %2–%3").arg(total).arg(total ? offset + 1 : 0).arg(qMin(total, offset + 150)));
            previous->setEnabled(offset > 0); next->setEnabled(offset + 150 < total);
        });
    }

    void loadRecord(const QString& key, bool automatic = false)
    {
        if (automatic ? localDirty : !leaveEditor()) return;
        selected = key;
        request("detail", {{"key", key}}, [this, key, automatic](const QJsonObject& result) {
            if (selected != key || (automatic && localDirty)) return;
            detail = result; draft = result["draft"].toObject(); recordRevision = result["revision"].toInt();
            localDirty = false;
            recordTitle->setText(result["name"].toString());
            recordInfo->setText(result["key"].toString() + "    Winner: " + result["winner"].toString());
            const bool isList = result["kind"].toString() == "LVLI";
            recordTabs->setEnabled(true);
            recordTabs->setTabEnabled(0, isList); recordTabs->setTabEnabled(2, isList);
            if (!automatic) recordTabs->setCurrentIndex(isList ? 0 : 1);
            fillEntries();
            usage->clear();
            for (const auto& pathValue : result["paths"].toArray()) {
                const auto path = pathValue.toArray(); QTreeWidgetItem* parent = nullptr;
                for (int i = path.size() - 1; i >= 0; --i) {
                    const auto node = path[i].toObject();
                    auto* item = new QTreeWidgetItem(QStringList{node["name"].toString(), node["kind"].toString(), node["via"].toString()});
                    item->setData(0, Qt::UserRole, node["key"]);
                    if (parent) parent->addChild(item); else usage->addTopLevelItem(item);
                    parent = item;
                }
            }
            usage->expandToDepth(1); usage->resizeColumnToContents(0);
            history->setRowCount(0);
            for (const auto& version : result["history"].toArray()) {
                const auto row = version.toObject(); const int n = history->rowCount(); history->insertRow(n);
                cell(history,n,0,row["plugin"].toString()); cell(history,n,1,QString::number(row["entries"].toArray().size()));
                cell(history,n,2,QString::number(row["added"].toInt())); cell(history,n,3,QString::number(row["removed"].toInt()));
            }
            history->resizeColumnsToContents(); scripts->clear();
            for (const auto& value : result["script_contexts"].toArray()) {
                const auto context = value.toObject();
                auto* parent = new QTreeWidgetItem(scripts, QStringList{context["script"].toString(), context["record"].toString()});
                for (const auto& refValue : context["related"].toArray()) {
                    const auto ref = refValue.toObject();
                    auto* item = new QTreeWidgetItem(parent, QStringList{ref["name"].toString(), ref["property"].toString()});
                    item->setData(0, Qt::UserRole, ref["key"]);
                }
            }
            scripts->resizeColumnToContents(0);
        });
    }

    void fillEntries()
    {
        rendering = true;
        const auto rows = draft["entries"].toArray(); entries->setRowCount(rows.size());
        for (int i = 0; i < rows.size(); ++i) {
            const auto row = rows[i].toObject();
            cell(entries,i,0,name(row["target"].toString())); cell(entries,i,1,row["target"].toString());
            int column = 2;
            for (const auto& field : {QString("level"), QString("count"), QString("chance")}) {
                auto* spin = new QSpinBox;
                spin->setRange(field == "count" ? 1 : 0, field == "chance" ? 100 : 65535);
                spin->setValue(row[field].toInt()); entries->setCellWidget(i,column++,spin);
                connect(spin, &QSpinBox::valueChanged, this, [this, i, field](int value) {
                    auto array = draft["entries"].toArray(); if (i >= array.size()) return;
                    auto row = array[i].toObject(); row[field] = value; array[i] = row; draft["entries"] = array; edited();
                });
            }
        }
        chance->setValue(draft["chance"].toInt());
        const int flags = draft["flags"].toInt();
        allLevels->setChecked(flags & 1); eachItem->setChecked(flags & 2); useAll->setChecked(flags & 4);
        entries->setColumnWidth(0,250); entries->setColumnWidth(1,235);
        for(int column=2; column<5; ++column) entries->setColumnWidth(column,90);
        eligible->clear(); rendering = false; apply->setEnabled(localDirty);
    }

    void addEntry()
    {
        if (draft.isEmpty()) return;
        QDialog dialog(this); dialog.setWindowTitle("Add entry"); dialog.resize(650,500);
        auto* layout = new QVBoxLayout(&dialog); auto* row = new QHBoxLayout;
        auto* type = new QComboBox; type->addItem("Weapons","WEAP"); type->addItem("Leveled lists","LVLI");
        auto* query = new QLineEdit; query->setPlaceholderText("Name, plugin or form ID");
        auto* find = new QPushButton("Search"); row->addWidget(type); row->addWidget(query,1); row->addWidget(find); layout->addLayout(row);
        auto* results = new QListWidget; layout->addWidget(results);
        auto* buttons = new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel); layout->addWidget(buttons);
        QPointer<QListWidget> guarded(results);
        auto searchRecords = [this, guarded, query, type]() {
            request("catalog",{{"kind",type->currentData().toString()},{"query",query->text()}},[guarded](QJsonObject value){
                if (!guarded) return;
                guarded->clear();
                for(const auto& v : value["items"].toArray()) { auto r=v.toObject(); auto* i=new QListWidgetItem(r["name"].toString()+" — "+r["key"].toString(),guarded); i->setData(Qt::UserRole,r); }
            });
        };
        connect(find,&QPushButton::clicked,&dialog,searchRecords); connect(query,&QLineEdit::returnPressed,&dialog,searchRecords);
        connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept); connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
        searchRecords();
        if (dialog.exec() == QDialog::Accepted && results->currentItem()) {
            const auto value = results->currentItem()->data(Qt::UserRole).toJsonObject();
            auto refs=detail["references"].toObject(); refs[value["key"].toString()]=value; detail["references"]=refs;
            auto array=draft["entries"].toArray(); array.append(QJsonObject{{"target",value["key"]},{"level",1},{"count",1},{"chance",0},{"extra",""},{"source",""}});
            draft["entries"]=array; edited(); fillEntries();
        }
    }

    QString describe(const QJsonObject& rule) const
    {
        const int flags=rule["flags"].toInt();
        QStringList lines{QString("%1; %2; chance of nothing: %3%").arg(flags&1?"All eligible levels":"Highest eligible level",flags&4?"Use all":"Single selection").arg(rule["chance"].toInt()), ""};
        const auto refs=preview["references"].toObject();
        for(const auto& value:rule["entries"].toArray()) {
            auto e=value.toObject();const auto key=e["target"].toString();
            lines << refs[key].toObject()["name"].toString(key) << QString("  %1 | level %2 | quantity %3 | none %4%").arg(key).arg(e["level"].toInt()).arg(e["count"].toInt()).arg(e["chance"].toInt());
        }
        return lines.join('\n');
    }

    void loadPreview()
    {
        if (!ready) return;
        request("preview",{},[this](QJsonObject result){
            preview=result; previewRevision=result["revision"].toInt();patchLists->clear();before->clear();after->clear();
            for(const auto& value:result["changes"].toArray()) {
                const auto c=value.toObject(); auto* item=new QTreeWidgetItem(patchLists,QStringList{c["name"].toString(),QString::number(c["added"].toInt()),QString::number(c["removed"].toInt()),QString::number(c["consumers"].toInt())});
                item->setData(0,Qt::UserRole,c);
            }
            exportButton->setEnabled(patchLists->topLevelItemCount()>0);
            if(patchLists->topLevelItemCount()) patchLists->setCurrentItem(patchLists->topLevelItem(0));
        });
    }

    void makeUi()
    {
        resize(1400,900); setWindowTitle("LL Maker");
        auto* bar=addToolBar("Actions"); bar->setMovable(false);
        saveAction=bar->addAction("Save");loadAction=bar->addAction("Load");undoAction=bar->addAction("Undo");
        bar->addSeparator();refreshAction=bar->addAction("Refresh");cancelAction=bar->addAction("Cancel loading");
        profile=new QLabel("Loading MO2 profile…");bar->addSeparator();bar->addWidget(profile);
        connect(saveAction,&QAction::triggered,this,[this]{if(localDirty){QMessageBox::information(this,"Save","Apply the record edits first.");return;}request("save",{{"revision",revision}},[this](QJsonObject){unsaved=false;status->setText("Draft saved.");});});
        connect(loadAction,&QAction::triggered,this,[this]{if(leaveEditor())request("load",{{"revision",revision}},[this](QJsonObject){unsaved=false;});});
        connect(undoAction,&QAction::triggered,this,[this]{if(leaveEditor())request("undo",{{"revision",revision}});});
        connect(refreshAction,&QAction::triggered,this,[this]{if(leaveEditor())request("scan",{});});
        connect(cancelAction,&QAction::triggered,this,[this]{request("cancel",{});});
        auto* main=new QWidget;auto* layout=new QVBoxLayout(main);layout->setContentsMargins(8,8,8,8);
        notice=new QLabel;notice->setWordWrap(true);notice->setTextInteractionFlags(Qt::TextSelectableByMouse);notice->hide();layout->addWidget(notice);
        tabs=new QTabWidget;layout->addWidget(tabs,1);setCentralWidget(main);
        auto* browser=new QWidget;auto* browserLayout=new QVBoxLayout(browser);browserLayout->setContentsMargins(0,0,0,0);
        auto* split=new QSplitter;browserLayout->addWidget(split);
        auto* left=new QWidget;auto* leftLayout=new QVBoxLayout(left);auto* searchRow=new QHBoxLayout;
        search=new QLineEdit;search->setPlaceholderText("Name, plugin or form ID");searchRow->addWidget(search,1);button(searchRow,"Search",[this]{offset=0;loadCatalog();});leftLayout->addLayout(searchRow);
        auto* paging=new QHBoxLayout;count=new QLabel("Loading…");paging->addWidget(count,1);
        previous=button(paging,"Previous",[this]{offset=qMax(0,offset-150);loadCatalog();});next=button(paging,"Next",[this]{offset+=150;loadCatalog();});leftLayout->addLayout(paging);
        catalog=new QListWidget;catalog->setAlternatingRowColors(true);leftLayout->addWidget(catalog,1);split->addWidget(left);
        auto* right=new QWidget;auto* rightLayout=new QVBoxLayout(right);
        recordTitle=new QLabel("Select a weapon.");auto font=recordTitle->font();font.setBold(true);recordTitle->setFont(font);rightLayout->addWidget(recordTitle);
        recordInfo=new QLabel;recordInfo->setTextInteractionFlags(Qt::TextSelectableByMouse);rightLayout->addWidget(recordInfo);
        recordTabs=new QTabWidget;recordTabs->setEnabled(false);rightLayout->addWidget(recordTabs,1);split->addWidget(right);split->setSizes({370,1000});
        auto* editPage=new QWidget;auto* editLayout=new QVBoxLayout(editPage);auto* flags=new QHBoxLayout;
        flags->addWidget(new QLabel("Chance of nothing:"));chance=new QSpinBox;chance->setRange(0,100);chance->setSuffix("%");flags->addWidget(chance);
        allLevels=new QCheckBox("All eligible levels");eachItem=new QCheckBox("Recalculate each item");useAll=new QCheckBox("Use all");
        flags->addWidget(allLevels);flags->addWidget(eachItem);flags->addWidget(useAll);flags->addStretch();editLayout->addLayout(flags);
        entries=table({"Weapon / list","Form ID","Min. level","Quantity","None %"});editLayout->addWidget(entries,1);
        auto* controls=new QHBoxLayout;
        button(controls,"Add",[this]{addEntry();});
        button(controls,"Remove",[this]{int i=entries->currentRow();auto a=draft["entries"].toArray();if(i>=0&&i<a.size()){a.removeAt(i);draft["entries"]=a;edited();fillEntries();}});
        button(controls,"Duplicate",[this]{int i=entries->currentRow();auto a=draft["entries"].toArray();if(i>=0&&i<a.size()){a.insert(i+1,a[i]);draft["entries"]=a;edited();fillEntries();}});
        controls->addStretch();button(controls,"Reset to source",[this]{draft=detail["base"].toObject();edited();fillEntries();});
        apply=button(controls,"Apply",[this]{request("rule",{{"key",selected},{"rule",draft},{"revision",recordRevision}},[this](QJsonObject){localDirty=false;unsaved=true;loadRecord(selected,true);loadCatalog();});});editLayout->addLayout(controls);
        auto* eval=new QHBoxLayout;eval->addWidget(new QLabel("Evaluation level:"));level=new QSpinBox;level->setRange(0,65535);level->setValue(25);eval->addWidget(level);
        button(eval,"Eligible entries",[this]{if(localDirty){QMessageBox::information(this,"Preview","Apply edits before previewing.");return;}request("eligibility",{{"key",selected},{"level",level->value()}},[this](QJsonObject r){QStringList lines;for(auto v:r["entries"].toArray()){auto e=v.toObject();lines<<QString("%1 — level %2, quantity %3").arg(e["name"].toString()).arg(e["level"].toInt()).arg(e["count"].toInt());}eligible->setPlainText(lines.isEmpty()?"No eligible entries.":lines.join('\n'));});});eval->addStretch();editLayout->addLayout(eval);
        eligible=textBox();eligible->setMaximumHeight(110);editLayout->addWidget(eligible);
        auto* explanation=new QLabel("Eligibility is evaluated for this list only. Nested lists, scripts and encounter context can change the result.");explanation->setWordWrap(true);editLayout->addWidget(explanation);
        recordTabs->addTab(editPage,"Entries");
        auto* usagePage=new QWidget;auto* usageLayout=new QVBoxLayout(usagePage);auto* usageNote=new QLabel("Static references, from inventory source to item. Template links are conditional. Double-click a record to inspect it.");usageNote->setWordWrap(true);usageLayout->addWidget(usageNote);
        usage=new QTreeWidget;usage->setHeaderLabels({"Record","Type","Reference"});usageLayout->addWidget(usage);recordTabs->addTab(usagePage,"Used by");
        auto* historyPage=new QWidget;auto* historyLayout=new QVBoxLayout(historyPage);history=table({"Plugin","Entries","Added","Removed"});historyLayout->addWidget(history);
        auto* historyControls=new QHBoxLayout;button(historyControls,"Use selected version's entries",[this]{auto h=detail["history"].toArray();int i=history->currentRow();if(i>=0&&i<h.size()){draft["entries"]=h[i].toObject()["entries"];edited();fillEntries();recordTabs->setCurrentIndex(0);}});historyControls->addStretch();historyLayout->addLayout(historyControls);recordTabs->addTab(historyPage,"Overrides");
        auto* scriptPage=new QWidget;auto* scriptLayout=new QVBoxLayout(scriptPage);auto* scriptNote=new QLabel("Related properties on the same script instance. These are references, not verified injection behavior.");scriptNote->setWordWrap(true);scriptLayout->addWidget(scriptNote);
        scripts=new QTreeWidget;scripts->setHeaderLabels({"Script / record","Attached record / property"});scriptLayout->addWidget(scripts);recordTabs->addTab(scriptPage,"Scripts");
        tabs->addTab(browser,"Weapons");auto* listPlaceholder=new QWidget;tabs->addTab(listPlaceholder,"Leveled lists");
        connect(tabs,&QTabWidget::currentChanged,this,[this,browser,split,listPlaceholder](int index){
            if(!leaveEditor()){const QSignalBlocker block(tabs);tabs->setCurrentIndex(lastTab);return;}
            lastTab=index;
            if(index<2){
                auto* target=index==0?browser:listPlaceholder;
                if(!target->layout())new QVBoxLayout(target);
                target->layout()->addWidget(split);
                offset=0;search->clear();selected.clear();detail={};draft={};
                recordTitle->setText(index==0?"Select a weapon.":"Select a leveled list.");recordInfo->clear();
                entries->setRowCount(0);history->setRowCount(0);usage->clear();scripts->clear();eligible->clear();
                recordTabs->setEnabled(false);loadCatalog();
            }
            else if(index==2)loadPreview();
        });
        connect(search,&QLineEdit::returnPressed,this,[this]{offset=0;loadCatalog();});
        connect(catalog,&QListWidget::currentItemChanged,this,[this](QListWidgetItem* item,QListWidgetItem*){if(item)loadRecord(item->data(Qt::UserRole).toString());});
        for(auto* tree:{usage,scripts})connect(tree,&QTreeWidget::itemDoubleClicked,this,[this](QTreeWidgetItem* item,int){auto key=item->data(0,Qt::UserRole).toString();if(!key.isEmpty())loadRecord(key);});
        connect(chance,&QSpinBox::valueChanged,this,[this](int v){draft["chance"]=v;edited();});
        for(auto* check:{allLevels,eachItem,useAll})connect(check,&QCheckBox::toggled,this,[this]{draft["flags"]=(allLevels->isChecked()?1:0)|(eachItem->isChecked()?2:0)|(useAll->isChecked()?4:0);edited();});
        auto* patchPage=new QWidget;auto* patchLayout=new QVBoxLayout(patchPage);
        auto* warning=new QLabel("Static list overrides only. Script injection and existing-save behavior are not changed. Export does not activate the patch in MO2.");warning->setWordWrap(true);patchLayout->addWidget(warning);
        patchLists=new QTreeWidget;patchLists->setHeaderLabels({"List","Added","Removed","Direct references"});patchLists->setMaximumHeight(180);patchLayout->addWidget(patchLists);
        auto* diff=new QSplitter;for(const auto& title:{QString("Winning source"),QString("Draft")}){auto* p=new QWidget;auto* l=new QVBoxLayout(p);l->addWidget(new QLabel(title));auto* box=textBox();l->addWidget(box);if(title=="Draft")after=box;else before=box;diff->addWidget(p);}patchLayout->addWidget(diff,1);
        auto* exportRow=new QHBoxLayout;button(exportRow,"Discard draft",[this]{if(QMessageBox::question(this,"Discard draft","Discard all draft rules?",QMessageBox::Discard|QMessageBox::Cancel,QMessageBox::Cancel)==QMessageBox::Discard)request("discard",{{"revision",revision}});});exportRow->addStretch();
        exportButton=button(exportRow,"Export ESP",[this]{request("export",{{"revision",previewRevision}},[this](QJsonObject result){status->setText("Exported: "+result["path"].toString());QDesktopServices::openUrl(QUrl::fromLocalFile(QFileInfo(result["path"].toString()).absolutePath()));});});exportButton->setEnabled(false);patchLayout->addLayout(exportRow);tabs->addTab(patchPage,"Patch (0)");
        connect(patchLists,&QTreeWidget::currentItemChanged,this,[this](QTreeWidgetItem* item,QTreeWidgetItem*){if(item){auto c=item->data(0,Qt::UserRole).toJsonObject();before->setPlainText(describe(c["before"].toObject()));after->setPlainText(describe(c["after"].toObject()));}});
        auto* pluginPage=new QWidget;auto* pluginLayout=new QVBoxLayout(pluginPage);plugins=table({"Order","Plugin","Type","Resolved file"});pluginLayout->addWidget(plugins,1);diagnostics=textBox();diagnostics->setMaximumHeight(140);pluginLayout->addWidget(diagnostics);tabs->addTab(pluginPage,"Plugins");
        status=new QLabel("Loading MO2 profile…");statusBar()->addWidget(status,1);progress=new QProgressBar;progress->setMaximumWidth(220);statusBar()->addPermanentWidget(progress);
        for(auto* action:{saveAction,loadAction,undoAction,refreshAction})action->setEnabled(false);
    }

    void startWorker()
    {
        QFile config(root+"/build/python.path");
        if(!config.open(QIODevice::ReadOnly)){notice->setText("Python path missing. Run Build.ps1.");notice->show();return;}
        const auto python=QString::fromUtf8(config.readAll()).trimmed();
        worker.setProgram(python);worker.setArguments({"-B","-m","llmaker.worker"});worker.setWorkingDirectory(root);
        auto env=QProcessEnvironment::systemEnvironment();env.insert("PYTHONDONTWRITEBYTECODE","1");env.insert("PYTHONIOENCODING","utf-8");env.insert("TEMP",root+"/workspace/temp");env.insert("TMP",root+"/workspace/temp");worker.setProcessEnvironment(env);
        connect(&worker,&QProcess::readyReadStandardOutput,this,[this]{incoming+=worker.readAllStandardOutput();while(incoming.contains('\n')){int end=incoming.indexOf('\n');auto line=incoming.left(end);incoming.remove(0,end+1);auto message=QJsonDocument::fromJson(line).object();if(message["event"].toString()=="state")setState(message["result"].toObject());else{int id=message["id"].toInt();auto callback=pending.take(id);if(callback)callback(message);}}});
        connect(&worker,&QProcess::readyReadStandardError,this,[this]{QFile file(root+"/workspace/parser.log");if(file.open(QIODevice::WriteOnly|QIODevice::Append))file.write(worker.readAllStandardError());});
        connect(&worker,&QProcess::finished,this,[this](int code,QProcess::ExitStatus){if(!closing){ready=false;notice->setText(QString("Parser stopped (exit %1). Close and relaunch LL Maker through MO2.").arg(code));notice->show();}auto callbacks=std::move(pending);pending.clear();for(auto& callback:callbacks)callback(QJsonObject{{"error","Parser stopped"}});});
        connect(&worker,&QProcess::errorOccurred,this,[this](QProcess::ProcessError){notice->setText(worker.errorString());notice->show();});
        job=CreateJobObjectW(nullptr,nullptr);
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};limits.BasicLimitInformation.LimitFlags=JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if(!job||!SetInformationJobObject(job,JobObjectExtendedLimitInformation,&limits,sizeof(limits))){notice->setText("Cannot establish parser process lifetime.");notice->show();return;}
        worker.start();
        if(!worker.waitForStarted(5000))return;
        HANDLE process=OpenProcess(PROCESS_SET_QUOTA|PROCESS_TERMINATE,FALSE,DWORD(worker.processId()));
        const bool assigned=process&&AssignProcessToJobObject(job,process);if(process)CloseHandle(process);
        if(!assigned){worker.kill();worker.waitForFinished(5000);notice->setText("Cannot bind parser lifetime to this window.");notice->show();}
    }

    void controlConnection()
    {
        while(auto* socket=control.nextPendingConnection()){
            socket->setParent(this);connect(socket,&QLocalSocket::disconnected,socket,&QObject::deleteLater);
            connect(socket,&QLocalSocket::readyRead,this,[this,socket]{
                if(socket->bytesAvailable()>4*1024*1024){socket->disconnectFromServer();return;}
                while(socket->canReadLine()){
                    const auto msg=QJsonDocument::fromJson(socket->readLine()).object();
                    if(msg["op"].toString()=="activate"){
                        showNormal();raise();activateWindow();
                        socket->write(QJsonDocument(QJsonObject{{"library",library}}).toJson(QJsonDocument::Compact)+'\n');socket->flush();
                        continue;
                    }
                    if(msg["token"].toString()!=token){socket->write("{\"error\":\"Invalid session\"}\n");socket->flush();continue;}
                    QPointer<QLocalSocket> guard(socket);
                    send(msg["op"].toString(),msg["args"].toObject(),[guard](const QJsonObject& result){if(guard){guard->write(QJsonDocument(result).toJson(QJsonDocument::Compact)+'\n');guard->flush();}});
                }
            });
        }
    }

protected:
    void closeEvent(QCloseEvent* event) override
    {
        if((localDirty||unsaved)&&QMessageBox::question(this,"Unsaved changes","Close LL Maker without saving the remaining changes?",QMessageBox::Discard|QMessageBox::Cancel,QMessageBox::Cancel)!=QMessageBox::Discard){event->ignore();return;}
        closing=true;control.close();QFile::remove(sessionFile);
        worker.closeWriteChannel();
        if(!worker.waitForFinished(5000)){worker.kill();worker.waitForFinished(5000);}
        if(job){CloseHandle(job);job=nullptr;}
        event->accept();
    }

public:
    Window(const QString& project, const QString& pipe) : root(project), library(injectedLibrary())
    {
        makeUi();QDir().mkpath(root+"/workspace/temp");
        token=QUuid::createUuid().toString(QUuid::WithoutBraces);
        control.setSocketOptions(QLocalServer::UserAccessOption);
        if(!control.listen(pipe)){notice->setText("Cannot open application control pipe: "+control.errorString());notice->show();return;}
        connect(&control,&QLocalServer::newConnection,this,[this]{controlConnection();});
        QDir().mkpath(root+"/workspace/sessions");sessionFile=root+QString("/workspace/sessions/%1.json").arg(QCoreApplication::applicationPid());
        QSaveFile file(sessionFile);if(file.open(QIODevice::WriteOnly)){file.write(QJsonDocument(QJsonObject{{"pipe",pipe},{"token",token},{"pid",qint64(QCoreApplication::applicationPid())}}).toJson());file.commit();}
        startWorker();
    }
    ~Window() override {if(job)CloseHandle(job);QFile::remove(sessionFile);}
};

int main(int argc,char** argv)
{
    QApplication app(argc,argv);app.setApplicationName("LL Maker");app.setOrganizationName("LLMaker");
    const QString root=QDir(QCoreApplication::applicationDirPath()).absoluteFilePath("..");
    const QString pipe="LLMaker.Native."+qEnvironmentVariable("USERNAME");
    QLocalSocket existing;existing.connectToServer(pipe);
    if(existing.waitForConnected(500)){
        existing.write("{\"op\":\"activate\"}\n");existing.flush();existing.waitForReadyRead(2000);
        const auto current=QJsonDocument::fromJson(existing.readLine()).object()["library"].toString();
        if(current.compare(injectedLibrary(),Qt::CaseInsensitive)!=0)QMessageBox::information(nullptr,"LL Maker already running","LL Maker is already open in another launch context. Close that window before launching it from a different MO2 instance.");
        return 0;
    }
    Window window(root,pipe);window.show();return app.exec();
}
