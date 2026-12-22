import {chromium} from 'playwright-core'
import {spawn} from 'node:child_process'
import {once} from 'node:events'
import {createInterface} from 'node:readline'
import assert from 'node:assert/strict'

const proc = spawn(process.env.PYTHON || 'python', ['ui_fixture.py'], {
  cwd:'../backend', windowsHide:true, stdio:['pipe','pipe','inherit']
})
let browser
try {
  const [port] = await Promise.race([
    once(createInterface({input:proc.stdout}),'line'),
    once(proc,'exit').then(()=>{throw Error('UI fixture stopped')})
  ])
  assert.match(port,/^\d+$/)
  browser=await chromium.launch({channel:'chrome',headless:true})
  const page=await browser.newPage({viewport:{width:1320,height:820}})
  page.setDefaultTimeout(10000)
  const errors=[]
  page.on('pageerror',e=>errors.push(e.message))
  await page.goto('http://127.0.0.1:'+port)
  const button=name=>page.getByRole('button',{name,exact:true})
  await page.getByText('New to Relay?',{exact:false}).click()
  await page.getByLabel('Email').fill('ui@example.test')
  await page.getByLabel('Password').fill('browser-test-pass')
  await button('Create account').click()
  await page.getByRole('checkbox',{name:'Memory'}).uncheck()
  const task=page.getByLabel('Task for Relay')
  await task.fill('Save inbox digest')
  const req=page.waitForRequest(r=>r.method()==='POST'&&r.url().endsWith('/api/runs'))
  await button('Submit task').click()
  assert.equal((await req).postDataJSON().use_memory,false)
  await button('Pause').click()
  await button('Resume').click()
  await button('Pause').waitFor()
  proc.stdin.write('tick\n')
  await page.locator('.state.completed').first().waitFor()
  assert.equal(await page.locator('progress').getAttribute('value'),'2')
  const download=page.waitForEvent('download')
  await page.locator('.file-link').first().click()
  assert.equal(await (await download).failure(),null)
  await page.getByText('Expand all',{exact:false}).click()
  await page.locator('.stage-info').nth(3).waitFor()
  console.log('PASS registration, memory control, pause, resume, SSE plan, download, activity')
  await task.fill('Search sample inbox Design')
  await button('Submit task').click()
  await button('Pause').waitFor()
  proc.stdin.write('tick\n')
  await button('Fork').waitFor()
  await button('Fork').click()
  await button('Stop').click()
  await page.locator('.state.cancelled').first().waitFor()
  await page.setViewportSize({width:390,height:844})
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
  await page.route('**/api/model-catalog',route=>route.fulfill({json:{
    default:'first',providers:[{id:'example',label:'Example',configured:true,status:'Ready',url:'',note:'',key_env:'',
      models:['first','second','third','paid'].map(id=>({id,label:id,available:true,tier:id==='paid'?'paid':'free'}))}]
  }}))
  await page.reload()
  await button('Auto switch · Off').click()
  await button('Free & local').click()
  assert.equal(await page.locator('.backup-list input:checked').count(),2)
  await button('Done').click()
  await button('Auto switch · 2').waitFor()
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
  console.log('PASS backup selection and exclusion of paid routes')
  assert.deepEqual(errors,[])
  console.log('PASS follow-up, fork, stop, mobile width, browser errors')
} finally {
  proc.stdin.end()
  await browser?.close()
}
