"""Regression: a banner over the column labels is not a lost leaderboard."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(next(p for p in Path(__file__).resolve().parents if (p/'capture_all.py').is_file())))
import capture_all as scan
from vs_frame_parser import is_rank_list


def box(text, x, y, width=75):
    return dict(text=text, x=x/1080, y=1-(y+10)/1920, height=20/1920, width=width/1080)


class LiveScanTests(unittest.TestCase):
    def test_announcement_hides_columns_not_the_board(self):
        markers=[box(s, 0, 80) for s in ('RANK','Rank','Today','This Week','My Alliance','PlayeCommander')]
        rows=[]
        for i in range(3):
            y=480+184*i
            rows += [box(str(42+i),40,y), box('Member',330,y-30), box('[TEST]Alliance',330,y+33), box('123,456',800,y)]
        self.assertTrue(is_rank_list(markers+rows))
        self.assertFalse(is_rank_list(markers))
        self.assertFalse(is_rank_list(rows))
        self.assertFalse(is_rank_list([b for b in markers+rows if b['text']!='My Alliance']))

    def test_one_bad_read_does_not_rescan_board(self):
        row={'rank':187,'player':'곰','diag':{'name_reads':{'곰':3,'ʕ•ᴥ•ʔ':3},'points_reads':{'123456':5,'12345':1}}}
        self.assertFalse(scan.live_movement([row]))
        row['diag']['points_reads']['12345']=2
        self.assertTrue(scan.live_movement([row]))

    def test_local_name_repair_is_bounded(self):
        from unittest.mock import Mock, patch
        row={'rank':1,'diag':{'name_reads':{'곰':2,'ʕ•ᴥ•ʔ':2},'n_clean':4}}
        store=Mock(); store.merge.return_value=[row]
        with patch.object(scan,'seek',return_value=False) as seek:
            self.assertEqual(scan.repair(None,'week',store,0,True),{})
            seek.assert_called_once_with(None,'week',0,1)

if __name__=='__main__': unittest.main()
